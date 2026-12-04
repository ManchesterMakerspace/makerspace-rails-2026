module EventsCalendar
  class Matching
    def self.words(title) = title.to_s.unicode_normalize(:nfkc).downcase(:fold).scan(/[[:alnum:]]+/)

    def self.link(event)
      title = words(event.name)
      return if event.eventbrite_event_id || event.draft? || event.removed || title.empty? || !event.starts_at || !event.ends_at
      scope = EventbriteEvent.where(starts_at: event.starts_at, ends_at: event.ends_at, series_parent: false)
      candidates = EventbriteIntegration::Configuration.scope_organizations(scope).filter_map do |candidate|
        tokens = words(candidate.name)
        next if tokens.empty? || (tokens - title).any?
        [tokens == title ? 0 : 1, -tokens.uniq.size, candidate.id.to_s, candidate.id]
      end
      winner = candidates.min
      GoogleEvent.where(id: event.id, eventbrite_event_id: nil).update_all(eventbrite_event_id: winner.last) if winner
    end

    def self.unavailable?(event)
      !event || %w[canceled cancelled deleted draft unpublished].include?(event.status)
    end

    def self.changed(event, destroyed: false)
      return unless GoogleEvent.calendar_id
      unless destroyed
        GoogleEvent.current.where(eventbrite_event_id: nil, starts_at: event.starts_at, ends_at: event.ends_at).each { |row| link(row) }
      end
      return unless destroyed || unavailable?(event)
      GoogleEvent.where(calendar_id: GoogleEvent.calendar_id, eventbrite_event_id: event.id, :status.ne => 'cancelled').each do |row|
        row.set(privacy_pending: true)
        begin
          EventbriteIntegration::Lease.with("events-calendar:#{row.calendar_id}") { protect(row.reload) }
        rescue EventbriteIntegration::Client::Deferred
          # Sync or a portal write owns this calendar. The pending marker is durable.
          next
        end
      end
    end

    def self.protect(row)
      return if row.visibility == 'private' && !row.privacy_pending
      row.set(privacy_pending: true)
      provider = Provider.new(row.calendar_id)
      remote = provider.get(row.google_event_id)
      if remote && remote.status != 'cancelled'
        provider.patch(remote, Provider::V3::Event.new(visibility: 'private')) unless remote.visibility == 'private'
        row.set(visibility: 'private', privacy_pending: false, privacy_error: nil)
      else
        row.set(removed: true, status: 'cancelled', privacy_pending: false, privacy_error: nil)
      end
    rescue Google::Apis::Error, Signet::AuthorizationError, Conflict => error
      row.set(privacy_error: error.message)
      Rails.logger.warn("Calendar privacy update pending for #{row.id}: #{error.class}")
    end
  end
end
