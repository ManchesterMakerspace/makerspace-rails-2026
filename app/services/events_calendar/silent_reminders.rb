module EventsCalendar
  module SilentReminders
    LABEL = /\A[[:space:]]*silent reminder[[:space:]]*\z/i

    def self.marked_google_links(ids = nil)
      return [] unless GoogleEvent.calendar_id
      scope = GoogleEvent.visible.where(venue_label: LABEL, :eventbrite_event_id.ne => nil)
      scope = scope.in(eventbrite_event_id: ids) if ids
      scope.distinct(:eventbrite_event_id)
    end

    def self.filter_eventbrites(events)
      events.each_slice(500).flat_map do |batch|
        linked = marked_google_links(batch.map(&:id)).to_set
        batch.reject { |event| LABEL.match?(event.venue_label) || linked.include?(event.id) }
      end
    end

    def self.staff_eventbrites(scope)
      scope.where(:venue_label.not => LABEL).not_in(id: marked_google_links)
    end

    def self.staff_google
      marked = EventbriteIntegration::Configuration.scope_organizations(
        EventbriteEvent.where(venue_label: LABEL, :series_parent.ne => true)
      ).pluck(:id)
      GoogleEvent.visible.where(:venue_label.not => LABEL).not_in(eventbrite_event_id: marked | marked_google_links)
    end

    # Catch old messages even if the change came from Google or predates rollout.
    # Compare against what Slack last accepted; keep failed sends and backoff intact.
    def self.reconcile_posted
      config = EventbriteIntegration::Configuration
      marked = config.scope_organizations(EventbriteEvent.where(:series_parent.ne => true))
        .any_of({ venue_label: LABEL }, { :_id.in => marked_google_links })
        .pluck(:organization_id, :eventbrite_id).group_by(&:first)
      receipts = config.scope_organizations(EventbriteSlackDelivery.where(mode: Service::SlackConnector.message_destination_mode,
        expired: false, :ts.ne => nil))
      conditions = [{ 'silenced_event_ids.0' => { '$exists' => true } }]
      ids_by_org = marked.transform_values { |pairs| pairs.map(&:last).to_set }
      ids_by_org.each { |org, ids| conditions << { organization_id: org, :event_ids.in => ids.to_a } }
      receipts.any_of(*conditions).select do |receipt|
        ids = ids_by_org[receipt.organization_id]
        silent = ids ? receipt.event_ids.select { |id| ids.include?(id) } : []
        next false if silent.sort == receipt.silenced_event_ids
        EventbriteIntegration::Announcements.dirty(receipt)
        true
      end
    end

    def self.refresh_google_receipts(row)
      occurrences = [{ organization_id: Reminders.organization, event_ids: row.google_event_id }]
      if row.eventbrite_event_id && (linked = EventbriteEvent.find(row.eventbrite_event_id))
        occurrences << { organization_id: linked.organization_id, event_ids: linked.eventbrite_id }
      end
      EventbriteSlackDelivery.where(expired: false, mode: Service::SlackConnector.message_destination_mode).any_of(*occurrences)
        .each { |receipt| EventbriteIntegration::Announcements.dirty(receipt) }
    end
  end
end
