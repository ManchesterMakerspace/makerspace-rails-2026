module EventsCalendar
  class Sync
    def self.snapshot_key(id) = "events_snapshot_#{Digest::SHA256.hexdigest(id)}"

    def self.run
      id = GoogleEvent.calendar_id
      return unless id
      Drafts.cleanup
      EventbriteIntegration::Lease.with("events-calendar:#{id}") do |check|
        now = Time.current
        staged = {}
        Provider.new(id).each_occurrence(now) do |event, zone|
          staged[event.id] = Provider.attributes(event, zone)
        end
        GoogleEvent.with_session do |session|
          session.with_transaction do
            check.call
            scope = GoogleEvent.where(calendar_id: id)
            staged.each do |google_id, attributes|
              row = scope.find_or_initialize_by(google_event_id: google_id)
              next if row.draft?
              row.update!(attributes.merge(synced_at: now))
              Matching.link(row)
            end
            scope.where(:portal_state.in => [nil, 'published'], :google_event_id.nin => staged.keys, removed: false).update_all(removed: true)
            SystemConfig.set(snapshot_key(id), now.utc.iso8601(3))
            SystemConfig.set("#{snapshot_key(id)}_error", '')
            check.call
          end
        end
        retry_privacy
        now
      end
    rescue StandardError => error
      stamp = SystemConfig.get(snapshot_key(id))
      age = stamp && (Time.current - Time.iso8601(stamp)).to_i
      message = "Google Calendar refresh failed: #{error.message}. Last snapshot: #{stamp || 'none'}#{age && " (#{age}s old)"}"
      SystemConfig.set("#{snapshot_key(id)}_error", message)
      raise message
    end

    def self.retry_privacy
      # Missing from a bounded list can also mean the event moved outside the window.
      GoogleEvent.where(calendar_id: GoogleEvent.calendar_id, :status.ne => 'cancelled', :eventbrite_event_id.ne => nil).each_slice(100) do |rows|
        parents = EventbriteEvent.in(id: rows.map(&:eventbrite_event_id)).only(:status).index_by(&:id)
        rows.each do |row|
          Matching.protect(row) if row.privacy_pending || Matching.unavailable?(parents[row.eventbrite_event_id])
        end
      end
    rescue StandardError => error
      # The snapshot has already committed. Retry linked occurrences on the next run.
      Service::ErrorReporter.notify(error, context: { operation: 'calendar_privacy_reconciliation' })
    end
    private_class_method :retry_privacy
  end
end
