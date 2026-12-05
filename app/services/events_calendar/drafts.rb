module EventsCalendar
  class Drafts
    V3 = Provider::V3
    class AuditError < StandardError; end

    def initialize(actor, params)
      @actor, @params = actor, params
    end

    def create
      request_id = @params[:request_id].to_s
      raise ArgumentError, 'A valid request ID is required.' unless request_id.match?(/\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z/i)
      times = Timing.bounds(@params)
      calendar = GoogleEvent.calendar_id || raise(ArgumentError, 'Google Calendar is disabled.')
      id = Digest::SHA256.hexdigest([calendar, @actor.id, request_id].join('/'))
      locked(calendar) do |check|
        row = GoogleEvent.where(calendar_id: calendar, google_event_id: id).first
        return row if row && %w[draft published].include?(row.portal_state)
        raise Conflict, 'This request has already been closed.' if row && row.portal_state != 'creating'
        row ||= GoogleEvent.create!(times.merge(calendar_id: calendar, google_event_id: id,
          creator_id: @actor.id, portal_state: 'creating', timezone: 'America/New_York'))
        finish_insert(row, Provider.new(calendar), check)
      rescue Google::Apis::Error, Signet::AuthorizationError
        audit(row, 'create_failed') if row
        raise
      end
    end

    def change(row, action)
      locked(row.calendar_id) do |check|
        row.reload
        editing = %w[edit delete].include?(action)
        allowed = editing ? row.editable_by?(@actor) : row.creator_id == @actor&.id
        raise Error::Forbidden.new unless allowed
        return row if action == 'publish' && row.portal_state == 'published'
        provider = Provider.new(row.calendar_id)
        if row.portal_state == 'creating' && action == 'hold'
          finish_insert(row, provider, check)
        end
        remote = provider.get(row.google_event_id)
        if %w[cancel delete].include?(action)
          return remove(row, provider, remote, action, check)
        end
        expected = editing ? 'published' : 'draft'
        raise Conflict, 'This event is no longer available to change.' unless row.portal_state == expected || (action == 'publish' && row.portal_state == 'publishing')
        if action == 'publish' && row.portal_state == 'publishing' && marker(remote) == 'published'
          verify!(row, remote, 'published')
          return persist(row, remote, 'published', 'published', check)
        end
        verify!(row, remote, expected)
        check_version!(row, remote) if editing
        row.assign_attributes(Timing.bounds(@params))
        shop = @params[:shop_id].presence
        raise ArgumentError, 'Choose an existing shop.' if shop && !Shop.where(id: shop).exists?
        row.shop_id = shop
        %i[name summary venue_label].each { |field| row[field] = @params[field].to_s.strip if @params.key?(field) }
        final = action != 'hold'
        if final && [row.name, row.summary, row.venue_label].any?(&:blank?)
          raise ArgumentError, 'Summary, description and location are required.'
        end
        visibility = editing ? @params[:visibility] : (final ? 'public' : 'private')
        raise ArgumentError, 'Choose a valid visibility.' unless %w[public default private confidential].include?(visibility)
        if row.eventbrite_event_id && (row.privacy_pending || Matching.unavailable?(EventbriteEvent.find(row.eventbrite_event_id))) && visibility != 'private'
          raise Conflict, 'The linked Eventbrite event is unavailable. Use private visibility.'
        end
        row.update!(portal_state: 'publishing') if action == 'publish'
        check.call
        updated = if !final && remote.start.date_time.to_time == row.starts_at && remote.end.date_time.to_time == row.ends_at
          remote
        else
          provider.patch(remote, body(row, final ? 'published' : 'draft', visibility))
        end
        persist(row, updated, final ? 'published' : 'draft', action == 'publish' ? 'published' : 'edited', check)
      rescue Google::Apis::Error, Signet::AuthorizationError
        audit(row, "#{action}_failed")
        raise
      end
    end

    def self.cleanup
      GoogleEvent.where(:portal_state.in => %w[creating draft cancelling publishing], :created_at.lt => 24.hours.ago).each do |row|
        new(nil, {}).expire(row)
      rescue StandardError => error
        Service::ErrorReporter.notify(error, context: { google_event: row.id.to_s })
      end
    end

    def expire(row)
      locked(row.calendar_id) do |check|
        row = GoogleEvent.find(row.id)
        return unless row&.draft? && row.created_at < 24.hours.ago
        provider = Provider.new(row.calendar_id)
        remote = provider.get(row.google_event_id)
        if marker(remote) == 'published'
          verify!(row, remote, 'published')
          return persist(row, remote, 'published', 'published', check)
        end
        remove(row, provider, remote, 'cancel', check)
      end
    end

    private

    def finish_insert(row, provider, check)
      remote = provider.insert(body(row, 'draft').tap { |event| event.id = row.google_event_id })
      persist(row, remote, 'draft', 'created', check)
    end

    def locked(calendar, &block) = EventbriteIntegration::Lease.with("events-calendar:#{calendar}", &block)
    def marker(remote) = remote&.extended_properties&.private&.fetch('portalState', nil)

    def verify!(row, remote, state)
      props = remote&.extended_properties&.private || {}
      valid = remote && remote.id == row.google_event_id && props['portalId'] == row.id.to_s &&
        props['portalCreator'] == row.creator_id.to_s && marker(remote) == state
      valid &&= remote.visibility == 'private' && remote.status == 'tentative' if state == 'draft'
      raise Conflict, 'Google event identity or state changed. Refresh before retrying.' unless valid
    end

    def body(row, state, visibility = 'private')
      draft = state == 'draft'
      time = ->(value) { V3::EventDateTime.new(date_time: value.utc.iso8601, time_zone: 'America/New_York') }
      V3::Event.new(summary: draft ? 'Private event hold' : row.name, description: draft ? nil : row.summary,
        location: draft ? nil : row.venue_label, start: time.call(row.starts_at), end: time.call(row.ends_at),
        visibility: visibility, status: draft ? 'tentative' : 'confirmed', transparency: 'opaque',
        extended_properties: V3::Event::ExtendedProperties.new(private: { 'portalId' => row.id.to_s,
          'portalCreator' => row.creator_id.to_s, 'portalState' => state }))
    end

    def persist(row, remote, state, verb, check)
      verify!(row, remote, state)
      attrs = Provider.attributes(remote, 'America/New_York')
      attrs.merge!(name: row.name, summary: row.summary, venue_label: row.venue_label) if state == 'draft'
      attrs.merge!(shop_id: row.shop_id, portal_state: state, synced_at: Time.current)
      transaction do
        check.call
        # The driver may retry this block. Read a fresh document on each attempt.
        stored = GoogleEvent.find(row.id) || raise(Conflict, 'This event has been removed.')
        stored.update!(attrs)
        if state == 'published'
          Matching.link(stored)
          SilentReminders.refresh_google_receipts(stored.reload)
        end
        audit(stored, verb)
      end
      row.reload
    end

    def remove(row, provider, remote, action, check)
      draft = action == 'cancel'
      raise Conflict, 'Event state changed.' unless draft ? row.draft? : row.portal_state == 'published'
      if remote && remote.status != 'cancelled'
        verify!(row, remote, draft ? 'draft' : 'published')
        check_version!(row, remote) unless draft
        row.set(portal_state: 'cancelling') if draft
        check.call
        provider.delete(remote)
      end
      transaction do
        check.call
        stored = GoogleEvent.find(row.id)
        if stored
          audit(stored, draft ? 'cancelled' : 'deleted')
          SilentReminders.refresh_google_receipts(stored) unless draft
          stored.destroy!
        end
      end
      nil
    end

    def check_version!(row, remote)
      return if remote.etag.present? && @params[:etag] == remote.etag
      row.update!(Provider.attributes(remote, row.timezone).merge(synced_at: Time.current))
      raise Conflict, 'This event changed. Reopen its details before editing.'
    end

    def transaction(&block)
      GoogleEvent.with_session { |session| session.with_transaction { block.call } }
    end

    def audit(row, verb)
      result = Service::AuditLogger.log(log_type: 'portal', event_type: "calendar_event_#{verb}",
        resource_type: 'GoogleEvent', resource_id: row.id, actor: @actor)
      raise AuditError, 'Could not record the calendar audit event. Retry to finish.' unless result
    end
  end
end
