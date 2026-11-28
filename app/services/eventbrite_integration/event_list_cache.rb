module EventbriteIntegration
  class EventListCache
    class Changed < StandardError; end
    class Damaged < StandardError; end
    class OutsideRetention < StandardError; end

    class << self
      def control = "eventbrite_lists:v1:#{Rails.env}:#{EventbriteEvent.collection.database.name}"

      def eligible(now)
        midnight = now.in_time_zone('America/New_York').beginning_of_day
        EventbriteEvent.where(:starts_at.ne => nil).any_of({ :starts_at.gte => midnight }, { :ends_at.gt => now })
      end

      def current?(start, finish, now = Time.current)
        start && (start >= now.in_time_zone('America/New_York').beginning_of_day || (finish && finish > now))
      end

      # nil means use the original Mongo query. [] is a complete cache hit.
      def fetch(scope, from:, to:, organizations:, audience:, now: Time.current)
        2.times do |attempt|
          generation, revision, pending, since = REDIS.hmget(control, 'generation', 'revision', 'pending', 'since')
          if generation && !pending && since && now.to_f >= since.to_f
            rows = index(generation).read(control, revision, from: from, to: to, organizations: organizations, audience: audience, now: now)
            if rows
              report(audience, attempt.zero? ? 'hit' : 'refill')
              return rows.select { |event| event._matches?(scope.selector) }
            end
          end
          break unless attempt.zero?
          rebuild!(now: now, observed: revision)
        end
        fallback(audience, reason: 'incomplete')
      rescue *DisplayCache::CACHE_ERRORS, Client::Deferred, Changed, Damaged, OutsideRetention => error
        fallback(audience, reason: error.class.name)
      end

      def fallback(audience, reason:)
        report(audience, 'mongo_fallback', reason: reason)
        nil
      end

      # The write lease covers only the local persistence and publication. A killed
      # writer leaves pending set; the next lease owner can repair from Mongo.
      def with_change(id = nil)
        outer = ActiveSupport::IsolatedExecutionState[:eventbrite_list_write]
        if outer
          outer[:id] = nil if outer[:id] != id
          return yield
        end
        with_write_lock(wait: true) do |check|
          generation, abandoned = REDIS.hmget(control, 'generation', 'pending')
          token = SecureRandom.uuid
          REDIS.hset(control, 'revision', token, 'pending', token)
          change = { id: id }
          check.call
          ActiveSupport::IsolatedExecutionState[:eventbrite_list_write] = change
          begin
            result = yield
          ensure
            ActiveSupport::IsolatedExecutionState.delete(:eventbrite_list_write)
          end
          check.call
          if generation && !abandoned && change[:id]
            attributes = EventbriteEvent.collection.find({ _id: id }, projection: projection).first
            stored = index(generation).store(id, attributes, now: Time.current, pending: token)
            generation = nil unless stored == 1
          else
            generation = nil
          end
          finish_write(token, generation)
          result
        rescue StandardError
          # Redis may have restarted during the Mongo write. Fence any snapshot
          # rebuilt in the meantime as well as readers of the interrupted generation.
          invalidate_after_interruption if token
          raise
        end
      end

      def rebuild!(now: Time.current, observed: :force)
        Lease.with("#{control}:refill") do |owned|
          promoted = nil
          original, revision = with_write_lock do
            current = REDIS.hget(control, 'revision')
            return if observed != :force && current != observed
            current ||= SecureRandom.uuid
            REDIS.hset(control, 'revision', current)
            [REDIS.hget(control, 'generation'), current]
          end
          generation = SecureRandom.uuid
          stage = index(generation)
          stage.create
          EventbriteEvent.collection.find(eligible(now).selector, projection: projection).each_slice(250) do |batch|
            owned.call
            replies = REDIS.pipelined do |pipeline|
              batch.each { |row| stage.store(row.fetch('_id'), row, now: now, redis: pipeline) }
            end
            raise Damaged unless replies.all? { |reply| reply == 1 }
          end
          with_write_lock do |check|
            check.call
            owned.call
            # Check and publish together, including after eviction or loss of a lease.
            promoted = REDIS.eval(<<~LUA, keys: [control, "#{control}:#{generation}"], argv: [revision, generation, SecureRandom.uuid, now.to_f])
              if redis.call('HGET', KEYS[1], 'revision') ~= ARGV[1] or not redis.call('HGET', KEYS[2], 'ready') then return 0 end
              redis.call('HSET', KEYS[1], 'generation', ARGV[2], 'revision', ARGV[3], 'since', ARGV[4])
              redis.call('HDEL', KEYS[1], 'pending')
              return 1
            LUA
            raise Changed unless promoted == 1
          end
          retire(original)
          true
        ensure
          retire(generation) if generation && promoted != 1
        end
      end

      private

      def index(generation) = EventListIndex.new("#{control}:#{generation}")
      def projection = EventListIndex::FIELDS.index_with { 1 }

      def retire(generation)
        index(generation).discard if generation && REDIS.hget(control, 'generation') != generation
      rescue *DisplayCache::CACHE_ERRORS => error
        # Unreachable generation keys also have absolute expiration deadlines.
        Rails.logger.warn("[EventbriteEventLists] deferred cleanup: #{error.class.name}")
      end

      def invalidate_after_interruption
        REDIS.multi do |transaction|
          transaction.hdel(control, 'generation')
          transaction.hset(control, 'revision', SecureRandom.uuid)
        end
      rescue *DisplayCache::CACHE_ERRORS
        # The pre-write pending marker remains the barrier while Redis is offline.
        nil
      end

      def finish_write(token, generation)
        result = REDIS.eval(<<~LUA, keys: [control], argv: [token, generation.to_s, SecureRandom.uuid])
          if redis.call('HGET', KEYS[1], 'pending') ~= ARGV[1] then return 0 end
          if ARGV[2] == '' then redis.call('HDEL', KEYS[1], 'generation') end
          redis.call('HSET', KEYS[1], 'revision', ARGV[3])
          redis.call('HDEL', KEYS[1], 'pending')
          return 1
        LUA
        raise Changed unless result == 1
      end

      def with_write_lock(wait: false)
        deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + 5
        entered = false
        begin
          Lease.with("#{control}:persistence") do |check|
            entered = true
            yield check
          end
        rescue Client::Deferred
          raise if entered || !wait || Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline
          sleep(0.05)
          retry
        end
      end

      def report(audience, outcome, **details)
        ActiveSupport::Notifications.instrument('read.eventbrite_event_lists', audience: audience, outcome: outcome, **details)
        Rails.logger.info("[EventbriteEventLists] audience=#{audience} outcome=#{outcome} #{details.values.join(' ')}")
      end
    end
  end
end
