module EventsCalendar
  class Provider
    V3 = Google::Apis::CalendarV3
    attr_reader :calendar_id

    def initialize(calendar_id = GoogleEvent.calendar_id, client: Service::GoogleWorkspace.calendar)
      raise ArgumentError, 'Google Calendar is disabled.' if calendar_id.blank?
      @calendar_id, @client = calendar_id, client
    end

    def each_occurrence(now)
      token = nil
      loop do
        page = @client.list_events(calendar_id, single_events: true, show_deleted: true,
          time_min: (now - 90.days).iso8601, time_max: (now + 12.months).iso8601, page_token: token)
        Array(page.items).each { |event| yield event, page.time_zone }
        token = page.next_page_token
        break if token.blank?
      end
    end

    def get(id)
      event = @client.get_event(calendar_id, id)
      raise Conflict, 'Google returned a different calendar occurrence.' if event && event.id != id
      event
    rescue Google::Apis::ClientError => error
      raise unless [404, 410].include?(error.status_code)
      # A missing calendar or lost access can also produce a 404.
      @client.get_calendar(calendar_id) if error.status_code == 404
      nil
    end

    def insert(body)
      @client.insert_event(calendar_id, body, send_updates: 'none')
    rescue Google::Apis::ClientError => error
      raise unless error.status_code == 409
      get(body.id) || raise
    end

    def patch(remote, body)
      @client.patch_event(calendar_id, remote.id, body, send_updates: 'none', options: conditional(remote))
    end

    def delete(remote)
      @client.delete_event(calendar_id, remote.id, send_updates: 'none', options: conditional(remote))
    end

    def self.attributes(event, calendar_zone)
      raise ArgumentError, 'Google returned an event without an ID.' if event.id.blank?
      return { status: 'cancelled', removed: true } if event.status == 'cancelled'
      timezone = (event.start.date ? calendar_zone : event.start.time_zone.presence || calendar_zone).presence || 'America/New_York'
      zone = ActiveSupport::TimeZone[timezone] || raise(ArgumentError, "Unknown calendar timezone #{timezone}")
      instant = ->(bound) { bound.date ? Date.iso8601(bound.date.to_s).in_time_zone(zone) : bound.date_time.to_time }
      { name: event.summary, summary: event.description, venue_label: event.location, public_url: event.html_link,
        starts_at: instant.call(event.start), ends_at: instant.call(event.end), timezone: timezone,
        date_start: event.start.date&.to_s, date_end: event.end.date&.to_s, series_id: event.recurring_event_id,
        original_start: (event.original_start_time&.date || event.original_start_time&.date_time)&.to_s,
        visibility: event.visibility.presence || 'default', status: event.status, etag: event.etag, removed: false }
    end

    private

    def conditional(remote)
      raise Conflict, 'Google returned no version. Refresh and retry.' if remote.etag.blank?
      { header: { 'If-Match' => remote.etag } }
    end
  end
end
