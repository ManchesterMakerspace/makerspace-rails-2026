# MongoDB owns the revision; an unavailable or restarted Redis cannot resurrect
# an obsolete list. A transaction's marker changes commit with its bookings.
class ReservationReadCache
  INDEX_FIELDS = %i[id cache_revision start_at end_at shop_id member_id tool_ids reservation_scope status].freeze
  EVENT = 'reservation_read_cache.write'

  def self.subscribe
    ActiveSupport::Notifications.subscribe(EVENT) do |_, *args|
      change = args.last
      session = Mongoid::Threaded.get_session
      options = { upsert: true, session: session }
      update = { '$set' => { revision: SecureRandom.uuid } }
      operator = change[:starting] ? '$addToSet' : '$pull'
      update[operator] = { writers: change.fetch(:writer) }
      state.update_one({ _id: 'bookings' }, update, **options)
    end
  end

  def self.with_change
    writer = SecureRandom.uuid
    ActiveSupport::Notifications.publish(EVENT, starting: true, writer: writer)
    begin
      yield
    ensure
      ActiveSupport::Notifications.publish(EVENT, starting: false, writer: writer)
    end
  end

  def self.state
    Reservation.collection.database[:reservation_cache_revisions]
  end

  def self.key(*parts)
    ['reservations-v1', Rails.env, Reservation.collection.database.name, *parts].join('/')
  end

  # Read-only callers, ascending start time with ID as deterministic tie break.
  # Historical rows are never retained past their end time.
  def self.rows(criteria, now: Time.current, upcoming_only: false)
    ordered = criteria.order_by(start_at: :asc, id: :asc)
    return ordered.to_a if Mongoid::Threaded.get_session
    revisions = state.find(_id: 'bookings')
    head = revisions.first || revisions.find_one_and_update(
      { '$setOnInsert' => { revision: SecureRandom.uuid, writers: [] } }, upsert: true, return_document: :after
    )
    return ordered.to_a unless Array(head['writers']).empty?
    since, index = Rails.cache.fetch(key('index', head.fetch('revision'))) do
      [now, Reservation.where(:end_at.gt => now).only(*INDEX_FIELDS).map(&:attributes)]
    end
    return ordered.to_a if now < since
    selected = index.select do |entry|
      entry['end_at'] > now && Reservation.instantiate(entry.dup)._matches?(criteria.selector)
    end
    keys = selected.to_h { |entry| [record_key(entry), entry['_id']] }
    hits = keys.empty? ? {} : Rails.cache.read_multi(*keys.keys)
    missing = keys.except(*hits.keys)
    unless missing.empty?
      Reservation.where(:id.in => missing.values).each do |record|
        cache_key = record_key(record.attributes)
        return ordered.to_a unless missing.key?(cache_key)
        hits[cache_key] = record.attributes
        expiry = record.checked_out_at || record.end_at
        Rails.cache.write(cache_key, record.attributes, expires_at: expiry) if expiry > now
      end
      return ordered.to_a unless hits.size == keys.size
    end
    rows = hits.values.map { |doc| Reservation.instantiate(doc.deep_dup) }
    rows.concat(criteria.and(:end_at.lte => now).to_a) unless upcoming_only
    rows.uniq(&:id).sort_by { |record| [record.start_at, record.id.to_s] }
  rescue Redis::BaseError, IOError, SystemCallError
    ordered.to_a
  end

  def self.record_key(entry)
    key('row', entry['_id'], entry['cache_revision'] || 'legacy')
  end
end
