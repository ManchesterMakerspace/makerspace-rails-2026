# Date pickers use Eastern calendar days. Keep timestamps from older clients
# (including the portal's HTTP dates) as exact instants.
class BillingHistoryRange
  ZONE = 'America/New_York'
  LOOKBACK_DAYS = 181

  def self.bounds(filters, member_scoped:)
    first = boundary(filters[:start_date])
    last = boundary(filters[:end_date], end_of_day: true)
    if member_scoped && !first && !last
      today = Time.current.in_time_zone(ZONE).to_date
      first = (today - LOOKBACK_DAYS).in_time_zone(ZONE).utc
      last = today.in_time_zone(ZONE).end_of_day.utc
    end
    if first && last && first > last
      raise Error::UnprocessableEntity.new('Start date must be on or before end date.')
    end

    { start_date: first, end_date: last }
  end

  def self.boundary(value, end_of_day: false)
    return if value.blank?
    if value.match?(/\A\d{4}-\d{2}-\d{2}\z/)
      day = Date.iso8601(value).in_time_zone(ZONE)
      return (end_of_day ? day.end_of_day : day).utc
    end

    value.include?(',') ? Time.httpdate(value) : Time.iso8601(value)
  rescue ArgumentError
    raise Error::UnprocessableEntity.new('Enter a valid billing date.')
  end
  private_class_method :boundary
end
