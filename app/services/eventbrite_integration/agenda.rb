module EventbriteIntegration
  class Agenda
    def self.today(now: Time.current)
      start = now.in_time_zone('America/New_York').beginning_of_day
      finish = start.tomorrow
      scope = Configuration.scope_organizations(EventbriteEvent.where(PublicEvents::VISIBILITY)).where(
        :status.in => %w[live started ended completed], :starts_at.gte => start, :starts_at.lt => finish)
      # The index retains each payload for 24 hours after its end or start.
      # Early occurrences can have expired during the last hour of a 25-hour day.
      cached = if start <= now - 24.hours
        EventListCache.fallback(:public, reason: 'retention')
      else
        EventListCache.fetch(scope, from: start, to: finish, organizations: Configuration.organization_ids,
          audience: :public, now: now)
      end
      rows = cached || scope.only(:name, :starts_at)
      rows.select { |row| row.name.present? }.sort_by { |row| [row.starts_at, row.id] }.map do |row|
        { name: row.name, starts_at: row.starts_at.utc.iso8601(3) }
      end
    end
  end
end
