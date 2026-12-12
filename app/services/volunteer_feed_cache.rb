# Each payload is shared by all callers. A writer invalidates the current
# generation before touching MongoDB. Readers during a write use committed Mongo
# data, and only the last overlapping writer refills the shared cache.
class VolunteerFeedCache
  TTL = 2.hours.to_i
  STATE = :volunteer_feed_writes
  CACHE_ERRORS = [Redis::BaseError, IOError, SystemCallError].freeze
  # Only interrupted writes need local bookkeeping. Keep their writer tokens so
  # this process can fence stale Redis data as soon as connectivity returns.
  INTERRUPTED = Concurrent::Map.new

  CHANGE = <<~LUA.freeze
    local now = tonumber(redis.call('TIME')[1])
    redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
    if ARGV[1] == 'start' then
      redis.call('ZADD', KEYS[2], now + ARGV[4], ARGV[2])
      redis.call('EXPIRE', KEYS[2], ARGV[4])
    else
      redis.call('ZREM', KEYS[2], ARGV[2])
    end
    redis.call('SET', KEYS[1], ARGV[3], 'EX', ARGV[4] * 2)
    return redis.call('ZCARD', KEYS[2])
  LUA

  READ = <<~LUA.freeze
    redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', redis.call('TIME')[1])
    if redis.call('EXISTS', KEYS[2]) == 1 then return {'dirty'} end
    local version = redis.call('GET', KEYS[1])
    if not version then
      version = ARGV[1]
      redis.call('SET', KEYS[1], version, 'EX', ARGV[2] * 2)
    end
    local json = redis.call('HGET', KEYS[3], 'json')
    if json and redis.call('HGET', KEYS[3], 'version') == version then
      return {'hit', json, version}
    end
    if redis.call('GET', KEYS[4]) == version then return {'busy'} end
    redis.call('SET', KEYS[4], version, 'EX', 30)
    return {'build', version}
  LUA

  REMOVE_DAMAGED = <<~LUA.freeze
    if redis.call('HGET', KEYS[1], 'version') == ARGV[1] and redis.call('HGET', KEYS[1], 'json') == ARGV[2] then
      redis.call('DEL', KEYS[1])
    end
  LUA

  PUBLISH = <<~LUA.freeze
    if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
    redis.call('HSET', KEYS[3], 'version', ARGV[1], 'json', ARGV[2])
    redis.call('EXPIRE', KEYS[3], ARGV[3])
    redis.call('DEL', KEYS[4])
    return 1
  LUA

  class << self
    def namespace = "volunteer_feeds:v1:#{Rails.env}:#{Mongoid.default_client.database.name}"

    # Own the batch outside the outer transaction, including retries and aborts.
    # Ensure also covers nontransactional operations that only partly succeeded.
    def batch
      return yield if ActiveSupport::IsolatedExecutionState[STATE]
      writes = {}
      ActiveSupport::IsolatedExecutionState[STATE] = writes
      begin
        yield
      ensure
        ActiveSupport::IsolatedExecutionState.delete(STATE)
        writes.each { |feed, token| finish(feed, token) }
      end
    end

    def with_session(model, &block)
      batch { model.with_session(&block) }
    end

    def changing(*feeds)
      batch do
        writes = ActiveSupport::IsolatedExecutionState[STATE]
        feeds.each do |feed|
          next if writes.key?(feed)
          token = writes[feed] = SecureRandom.uuid
          change(feed, 'start', token)
        end
        yield
      end
    end

    def fetch(feed)
      date = VolunteerTask.business_date if feed == :bounties
      return build(feed, date) unless repair_interrupted(feed)
      keys = keys_for(feed, date)
      deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + 1
      loop do
        reply = redis { REDIS.eval(READ, keys: keys, argv: [SecureRandom.uuid, TTL]) }
        status, value, version = reply
        case status
        when 'hit'
          data = decode(feed, value)
          return data if data
          Rails.logger.warn("[VolunteerFeedCache] #{feed} cached JSON unreadable")
          redis { REDIS.eval(REMOVE_DAMAGED, keys: [keys[2]], argv: [version, value]) }
        when 'build'
          rows = build(feed, date)
          stored = redis { REDIS.eval(PUBLISH, keys: keys, argv: [value, rows.to_json, TTL]) }
          return rows unless stored == 0 # A concurrent mutation superseded the read.
        when 'busy'
          sleep(0.025)
        else
          break # A write is in flight or Redis is unavailable.
        end
        break if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline
      end
      build(feed, date)
    end

    private

    def decode(feed, json)
      data = JSON.parse(json)
      return unless data.is_a?(Hash) && data['public'].is_a?(Array)
      kiosk = data['kiosk']
      if feed == :leaderboard
        data if kiosk.is_a?(Array)
      elsif kiosk.is_a?(Hash) && %w[tasks opportunities].all? { |key| kiosk[key].is_a?(Array) }
        data if data['candidates'].is_a?(Array)
      end
    rescue JSON::ParserError
      nil
    end

    def keys_for(feed, date = nil)
      prefix = "#{namespace}:#{feed}"
      data = date ? "#{prefix}:#{date}" : "#{prefix}:rows"
      ["#{prefix}:version", "#{prefix}:writers", data, "#{data}:builder"]
    end

    def build(feed, date)
      feed == :bounties ? VolunteerFeeds.bounties(date) : VolunteerFeeds.leaderboard
    end

    def change(feed, phase, token)
      redis { REDIS.eval(CHANGE, keys: keys_for(feed).first(2), argv: [phase, token, SecureRandom.uuid, TTL]) }
    end

    def finish(feed, token)
      remaining = change(feed, 'finish', token)
      if remaining.nil?
        INTERRUPTED[[namespace, feed, token]] = true
      elsif remaining.zero?
        fetch(feed)
      end
    rescue StandardError => error
      # The write has already completed. A later cache miss can retry the fill.
      Rails.logger.warn("[VolunteerFeedCache] #{feed} regeneration failed: #{error.class}")
    end

    def repair_interrupted(feed)
      return true if INTERRUPTED.empty?
      current = namespace
      INTERRUPTED.each_key do |key|
        next unless key[0] == current && key[1] == feed
        return false if change(feed, 'finish', key[2]).nil?
        INTERRUPTED.delete(key)
      end
      true
    end

    def redis
      yield
    rescue *CACHE_ERRORS => error
      Rails.logger.warn("[VolunteerFeedCache] Redis unavailable: #{error.class}")
      nil
    end
  end
end
