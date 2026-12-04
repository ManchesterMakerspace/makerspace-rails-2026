module EventsCalendar
  class Timing
    ZONE = ActiveSupport::TimeZone['America/New_York']

    def self.bounds(params)
      hours = params[:duration].to_s
      raise ArgumentError, 'Choose a whole-hour duration from 1 to 24.' unless hours.match?(/\A(?:[1-9]|1\d|2[0-4])\z/)
      value = params[:local_start].to_s
      raise ArgumentError, 'Enter a valid Eastern start date and time.' unless value.match?(/\A\d{4}-\d\d-\d\dT\d\d:\d\d\z/)
      wall = DateTime.iso8601(value)
      raise ArgumentError, 'Enter a valid Eastern start date and time.' unless wall.strftime('%Y-%m-%dT%H:%M') == value
      periods = ZONE.tzinfo.periods_for_local(wall)
      raise ArgumentError, 'That Eastern time does not exist. Choose another time.' if periods.empty?
      period = periods.one? ? periods.first : periods.find { |p| p.utc_total_offset.to_s == params[:utc_offset].to_s }
      raise ArgumentError, 'Choose the first or second occurrence of this Eastern time.' unless period
      start = Time.utc(wall.year, wall.month, wall.day, wall.hour, wall.minute) - period.utc_total_offset
      { starts_at: start, ends_at: start + hours.to_i.hours }
    end
  end
end
