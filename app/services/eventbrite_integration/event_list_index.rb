module EventbriteIntegration
  # An immutable generation name isolates a staged refill from live readers.
  # The manifest tracks index cardinalities so eviction cannot masquerade as an empty list.
  class EventListIndex
    FIELDS = (PublicEvents::FIELDS | (Presenter::FIELDS & EventbriteEvent.fields.keys) |
      %w[_id created_at restricted]).freeze

    def initialize(prefix)
      @prefix = prefix
    end

    def create
      REDIS.hset(@prefix, 'ready', '1')
      # Also reclaim the index if its builder dies before promotion.
      REDIS.expire(@prefix, 2.days.to_i)
    end

    REMOVE = <<~LUA.freeze
      local function groups(org, public)
        if public == '1' then return {'all', org, 'public:all', 'public:' .. org} end
        return {'all', org}
      end
      local function remove(id)
        local old = redis.call('HGET', KEYS[1], id)
        if not old then return end
        local org, public, member = string.match(old, '^([^|]+)|([01])|(.+)$')
        for _, group in ipairs(groups(org, public)) do
          redis.call('ZREM', KEYS[1] .. ':' .. group, member)
          redis.call('HINCRBY', KEYS[1], group, -1)
        end
        redis.call('HDEL', KEYS[1], id)
        redis.call('DEL', KEYS[1] .. ':row:' .. id)
        redis.call('ZREM', KEYS[1] .. ':prune', id)
      end
    LUA

    STORE = (REMOVE + <<~LUA).freeze
      if KEYS[2] and redis.call('HGET', KEYS[2], 'pending') ~= table.remove(ARGV) then return 0 end
      if not redis.call('HGET', KEYS[1], 'ready') then return 0 end
      remove(ARGV[1])
      if #ARGV == 1 then return 1 end
      local id, org, start, expiry, body, public = unpack(ARGV)
      local member = id .. '|' .. expiry
      redis.call('HSET', KEYS[1], id, org .. '|' .. public .. '|' .. member)
      -- Keep index metadata beyond the lifetime of its payloads, including on a 25-hour day.
      local deadline = math.max(tonumber(start) + 172800000, tonumber(expiry))
      local now = redis.call('TIME')
      local remaining = deadline - tonumber(now[1]) * 1000 - math.floor(tonumber(now[2]) / 1000)
      local function extend(key)
        local ttl = redis.call('PTTL', key)
        if ttl == -1 or ttl < remaining then redis.call('PEXPIREAT', key, deadline) end
      end
      local cleanup = KEYS[1] .. ':prune'
      redis.call('ZADD', cleanup, math.max(tonumber(start) + 86400000, tonumber(expiry)), id)
      extend(cleanup)
      for _, group in ipairs(groups(org, public)) do
        local key = KEYS[1] .. ':' .. group
        redis.call('ZADD', key, start, member)
        redis.call('HINCRBY', KEYS[1], group, 1)
        extend(key)
      end
      extend(KEYS[1])
      local row = KEYS[1] .. ':row:' .. id
      redis.call('SET', row, body)
      redis.call('PEXPIREAT', row, expiry)
      return 1
    LUA

    READ = (REMOVE + <<~LUA).freeze
      if redis.call('HGET', KEYS[2], 'revision') ~= ARGV[1] or
         redis.call('HEXISTS', KEYS[2], 'pending') == 1 or
         not redis.call('HGET', KEYS[1], 'ready') then return false end
      -- Prune prior days for all organizations, even if only a narrow staff range is read.
      for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[1] .. ':prune', '-inf', ARGV[4], 'LIMIT', 0, 256)) do
        remove(id)
      end
      local result = {}
      for i = 6, #ARGV do
        local group = ARGV[i]
        local key = KEYS[1] .. ':' .. group
        if redis.call('ZCARD', key) ~= tonumber(redis.call('HGET', KEYS[1], group) or 0) then return false end
        local matches = redis.call('ZRANGEBYSCORE', key, ARGV[2], ARGV[3], 'WITHSCORES')
        local ids = {}
        for j = 1, #matches, 2 do
          local id, expiry = string.match(matches[j], '^([^|]+)|(%-?%d+)$')
          if not expiry then return false end
          if tonumber(expiry) <= tonumber(ARGV[4]) then
            if tonumber(matches[j+1]) < tonumber(ARGV[5]) then
              remove(id)
            else
              return 'outside_retention'
            end
          else
            table.insert(ids, id)
          end
        end
        for j = 1, #ids, 256 do
          local keys = {}
          for n = j, math.min(j+255, #ids) do table.insert(keys, KEYS[1] .. ':row:' .. ids[n]) end
          local rows = redis.call('MGET', unpack(keys))
          for n, row in ipairs(rows) do
            if not row then return false end
            table.insert(result, {ids[j+n-1], row})
          end
        end
      end
      return result
    LUA

    def self.milliseconds(time) = (time.to_r * 1000).floor
    def self.group(org) = "org:#{Digest::SHA256.hexdigest(org)}"

    def store(id, attributes, now:, redis: REDIS, pending: nil)
      args = [id.to_s]
      start = attributes&.fetch('starts_at', nil)
      finish = attributes&.fetch('ends_at', nil)
      if EventListCache.current?(start, finish, now)
        expiry = self.class.milliseconds(finish || start) + 86_400_000
        visible = Mongoid::Matcher::Expression.matches?(attributes, PublicEvents::VISIBILITY)
        args.concat([self.class.group(attributes.fetch('organization_id')), self.class.milliseconds(start),
          expiry, BSON::Document.new(attributes.slice(*FIELDS)).to_bson.to_s, visible ? '1' : '0'])
      end
      keys = [@prefix]
      if pending
        keys << EventListCache.control
        args << pending
      end
      redis.eval(STORE, keys: keys, argv: args)
    end

    def read(control, revision, from:, to:, organizations:, audience:, now:)
      groups = organizations.empty? ? ['all'] : organizations.uniq.map { |org| self.class.group(org) }
      groups = groups.map { |group| "public:#{group}" } if audience == :public
      raw = REDIS.eval(READ, keys: [@prefix, control], argv: [revision,
        from ? self.class.milliseconds(from) : '-inf', to ? "(#{self.class.milliseconds(to)}" : '+inf',
        self.class.milliseconds(now), self.class.milliseconds(now.in_time_zone('America/New_York').beginning_of_day), *groups])
      raise EventListCache::OutsideRetention if raw == 'outside_retention'
      raw&.map do |id, bytes|
        return unless bytes.bytesize >= 5 && bytes.unpack1('l<') == bytes.bytesize && bytes.end_with?("\0")
        attributes = BSON::Document.from_bson(BSON::ByteBuffer.new(bytes))
        return unless attributes['_id'].is_a?(BSON::ObjectId) && attributes['_id'].to_s == id &&
          attributes['organization_id'].is_a?(String) && attributes['starts_at'].is_a?(Time)
        EventbriteEvent.instantiate(attributes.slice(*FIELDS))
      end
    rescue BSON::Error, ArgumentError, RangeError, EOFError
      nil
    end

    def discard
      # The manifest owns these keys. Do not scan unrelated Redis databases or namespaces.
      REDIS.hscan_each(@prefix).each_slice(256) do |batch|
        keys = batch.filter_map do |field, _|
          next if field == 'ready'
          BSON::ObjectId.legal?(field) ? "#{@prefix}:row:#{field}" : "#{@prefix}:#{field}"
        end
        REDIS.unlink(*keys) unless keys.empty?
      end
      REDIS.unlink(@prefix, "#{@prefix}:prune")
    end
  end
end
