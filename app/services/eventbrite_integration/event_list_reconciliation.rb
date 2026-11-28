module EventbriteIntegration
  # Reuse inventory already read by this invocation. A resumed backfill also
  # discovers occurrences on provider pages preceding its saved continuation.
  class EventListReconciliation
    def initialize(client)
      @client = client
      @inventory = Announcements.new(client)
      @refreshed = Set.new
      @started = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    end

    def self.occurrence?(event)
      !event.series_parent && event.status != 'deleted' && EventListCache.current?(event.starts_at, event.ends_at)
    end

    def self.import_current(sync, data, read_started_at:)
      start, finish = %w[start end].map { |field| Time.iso8601(data.dig(field, 'utc')) if data.dig(field, 'utc').present? }
      sync.import_event(data, read_started_at: read_started_at) if EventListCache.current?(start, finish)
    end

    def refresh(event, persist_classes: false)
      return false unless self.class.occurrence?(event)
      @inventory.refresh(event, reconcile: true, persist_classes: persist_classes)
      @refreshed.add(event.id)
      true
    end

    def finish!(already_refreshed = [])
      @refreshed.merge(already_refreshed)
      scope = Configuration.scope_organizations(EventListCache.eligible(Time.current))
      scope.only(:organization_id, :eventbrite_id, :series_parent, :status, :starts_at, :ends_at).each do |event|
        refresh(event) unless @refreshed.include?(event.id)
      end
      # A webhook racing the Mongo scan only requires repeating the local fill.
      attempts = 0
      begin
        EventListCache.rebuild!
      rescue EventListCache::Changed, Client::Deferred
        attempts += 1
        raise if attempts >= 3
        sleep(attempts)
        retry
      end
      report('complete')
    end

    def report(outcome)
      return if @reported
      Rails.logger.info("[EventbriteEventLists] reconciled=#{@refreshed.size} provider_requests=#{@client.request_count.to_i} duration_s=#{elapsed} outcome=#{outcome}")
      @reported = true
    end

    private

    def elapsed = (Process.clock_gettime(Process::CLOCK_MONOTONIC) - @started).round(2)
  end
end
