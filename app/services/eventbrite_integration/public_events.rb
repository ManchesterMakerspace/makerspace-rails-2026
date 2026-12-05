module EventbriteIntegration
  class PublicEvents
    class InvalidFilter < StandardError; end
    FIELDS = %w[eventbrite_id name starts_at ends_at timezone summary venue_label status public_url image_url tickets_remaining].freeze
    VISIBILITY = { 'listed' => true, 'invalidated_at' => nil, 'restricted' => { '$ne' => true },
      'series_parent' => { '$ne' => true }, 'status' => { '$nin' => %w[draft deleted] } }.freeze

    def self.list(params, now: Time.current, html: false)
      # Mongo stores and compares BSON timestamps at millisecond precision.
      now = Time.at((now.to_r * 1000).floor / 1000r).utc
      days = integer(params.fetch(:max_days, '31'), :max_days, minimum: 1)
      minimum = integer(params[:min_tickets_remaining], :min_tickets_remaining, minimum: 0) if params.key?(:min_tickets_remaining)
      # BSON stores dates as signed 64-bit milliseconds.
      max_seconds = (2**63 - 1) / 1000 - now.to_i - 1
      raise InvalidFilter, 'max_days exceeds the supported date range.' if days * 86_400 > max_seconds
      finish = now + days * 86_400

      title = {}
      { name: '$regex', notname: '$not' }.each do |key, operator|
        next unless params.key?(key)
        value = params[key]
        raise InvalidFilter, "#{key} must be text." unless value.is_a?(String) && !value.include?("\0")
        needle = value.strip
        title[operator] = /#{Regexp.escape(needle)}/i if needle.present?
      end
      select_window = lambda do |scope|
        scope = scope.where(name: title) if title.any?
        scope.where(:starts_at.lt => finish).any_of({ :starts_at.gte => now }, { :ends_at.gt => now })
      end
      events = select_window.call(Configuration.scope_organizations(EventbriteEvent.where(VISIBILITY)))
      events = events.where(:tickets_remaining.gte => minimum) if minimum
      cached = EventListCache.fetch(events, from: nil, to: finish, organizations: Configuration.organization_ids,
        audience: :public, now: now)
      records = EventsCalendar::SilentReminders.filter_eventbrites(cached || events.only(*FIELDS))
      rows = records.map do |event|
        FIELDS.index_with { |field| event.public_send(field) }
          .merge('source' => 'Eventbrite', 'google_event_id' => nil, 'sort_id' => event.id.to_s)
      end
      if GoogleEvent.calendar_id
        select_window.call(GoogleEvent.public_occurrences).each do |event|
          row = FIELDS.index_with { |field| event.attributes[field] }
          row.merge!('source' => 'Google', 'google_event_id' => event.google_event_id, 'sort_id' => event.id.to_s)
          row.merge!('date_start' => event.date_start, 'date_end' => event.date_end) if html
          rows << row
        end
      end
      rows.sort_by! { |row| [row.fetch('starts_at'), row.fetch('source'), row['eventbrite_id'] || row['google_event_id'], row.fetch('sort_id')] }
      rows.each do |row|
        row.delete('sort_id')
        %w[public_url image_url].each { |key| row[key] = nil unless AnnouncementMessage.safe_url(row[key]) }
      end
    end

    def self.integer(value, key, minimum:)
      unless value.is_a?(String) && value.match?(/\A\d{1,19}\z/) && value.to_i.between?(minimum, 2**63 - 1)
        raise InvalidFilter, "#{key} must be a whole number of at least #{minimum} within the supported range."
      end
      value.to_i
    end
    private_class_method :integer
  end
end
