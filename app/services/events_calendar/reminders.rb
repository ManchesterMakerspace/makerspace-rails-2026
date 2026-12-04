module EventsCalendar
  class Reminders
    def self.organization = "google:#{Digest::SHA256.hexdigest(GoogleEvent.calendar_id.to_s)}"

    def self.upcoming(days)
      return [] unless SystemConfig.get(Sync.snapshot_key(GoogleEvent.calendar_id))
      now = Time.current
      day = now.in_time_zone(Timing::ZONE).to_date.iso8601
      dispatcher = EventbriteIntegration::Announcements
      groups = GoogleEvent.visible.where(:starts_at.gte => now, :starts_at.lt => now + days * 86_400,
        eventbrite_event_id: nil, privacy_pending: false, status: 'confirmed', :visibility.in => %w[default public])
        .group_by { |row| row.series_id.presence || row.google_event_id }
      deliveries = groups.map do |scope, rows|
        dispatcher.request_delivery(organization, scope, 'reminder', rows.map(&:google_event_id), day: day)
      end
      # Posted messages keep their original occurrences, even outside today's window.
      requested = deliveries.map(&:id).to_set
      EventbriteSlackDelivery.where(organization_id: organization, mode: Service::SlackConnector.message_destination_mode,
        :ts.ne => nil, expired: false).each do |receipt|
        next if requested.include?(receipt.id)
        next if message_digest(payload(receipt)) == receipt.calendar_message_digest
        deliveries << dispatcher.request_delivery(organization, receipt.scope_id, 'reminder', [], day: receipt.day)
      end
      deliveries
    end

    def self.records(delivery)
      return [] unless GoogleEvent.calendar_id && delivery.organization_id == organization
      GoogleEvent.current.in(google_event_id: delivery.event_ids).order_by(starts_at: 1, google_event_id: 1).select(&:announceable?)
    end

    def self.message_digest(payload) = Digest::SHA256.hexdigest(payload.to_json)

    def self.payload(delivery)
      rows = records(delivery)
      if delivery.ts.blank?
        return unless delivery.day == Time.current.in_time_zone(Timing::ZONE).to_date.iso8601
        rows = rows.select { |r| r.starts_at > Time.current }
      end
      if rows.empty?
        return unless delivery.ts
        text = 'This calendar reminder has been withdrawn.'
        return { text: text, blocks: [EventbriteIntegration::AnnouncementMessage.section(text)] }
      end
      blocks = rows.first(20).flat_map do |row|
        date = if row.date_start
          [row.date_start, (Date.iso8601(row.date_end) - 1).iso8601].uniq.join(' – ')
        else
          row.starts_at.in_time_zone(row.timezone).strftime('%a, %b %-d at %-I:%M %p %Z')
        end
        content = [row.name, date, row.venue_label].compact_blank.join("\n")
        block = [EventbriteIntegration::AnnouncementMessage.section(content)]
        if EventbriteIntegration::AnnouncementMessage.safe_url(row.public_url)
          block << { type: 'actions', elements: [{ type: 'button', text: { type: 'plain_text', text: 'View calendar event' }, url: row.public_url }] }
        end
        block
      end
      { text: ERB::Util.html_escape("Upcoming: #{rows.first.name}"), blocks: blocks }
    end
  end
end
