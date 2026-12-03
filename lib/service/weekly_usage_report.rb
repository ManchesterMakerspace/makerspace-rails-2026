module Service
  # The Wednesday usage report for the membership channel: one line saying how many people
  # have been actively using the space over the past month, with a link to the analytics page.
  # It replaces the old "north star" Lambda. It posts a count only, never a name, and only
  # reads.
  #
  # Active means three or more counted check-ins under one name in the past month. Going
  # through that name's check-ins in time order, one counts only when it is more than 24 hours
  # after the last counted one, so several door taps in a day are a single visit.
  class WeeklyUsageReport
    TIME_ZONE = 'America/New_York'.freeze
    PERIOD = 1.month
    MIN_COUNTED_CHECKINS = 3
    MIN_GAP = 24.hours.to_i
    # Names that are not people. The portal's own "Landlord Fob" record is excluded as well.
    EXCLUDED_NAMES = ['Landlords Fob', "Landlord's Fob 2", 'Landlord Fob'].freeze

    def self.report_day?(now = Time.current)
      now.in_time_zone(TIME_ZONE).wednesday?
    end

    # Posts the report and returns the count it reported.
    def self.run!(now: Time.current)
      report = new(now: now)
      count = report.active_members
      ::Service::SlackConnector.send_slack_message(report.message(count), ::Service::SlackConnector.membership_channel)
      count
    end

    def initialize(now: Time.current)
      @now = now
    end

    # Names with enough counted check-ins in the period.
    def active_members
      counted_checkins_by_name.count { |_, counted| counted >= MIN_COUNTED_CHECKINS }
    end

    def message(count)
      noun = count == 1 ? 'member' : 'members'
      "We have had #{count} #{noun} actively using the makerspace the past 1 month\n" \
        "<#{Rails.configuration.x.app_base_url}/admin/analytics|View the analytics>"
    end

    private

    attr_reader :now

    # { name => number of counted check-ins }. Times are normalised by CheckinTimeHelper, which
    # handles the mixed seconds and milliseconds in `timeOf` and `time`.
    def counted_checkins_by_name
      start_seconds = (now - PERIOD).to_i
      end_seconds = now.to_i

      times = Hash.new { |hash, name| hash[name] = [] }
      ::Mongoid.default_client[:checkins].find(
        '$or' => ::CheckinTimeHelper.dual_unit_or_query(start_seconds * 1000, end_seconds * 1000)
      ).projection(name: 1, timeOf: 1, time: 1).each do |doc|
        name = doc['name'].to_s.strip
        next if name.empty? || excluded?(name)

        seconds = ::CheckinTimeHelper.normalize_to_seconds(doc['timeOf'].presence || doc['time'])
        # The query matched one of the two fields; the one used here must be in the period too.
        next if seconds.nil? || seconds < start_seconds || seconds > end_seconds

        times[name] << seconds
      end

      times.transform_values { |seconds| count_visits(seconds.sort) }
    end

    def count_visits(sorted_seconds)
      last_counted = nil
      sorted_seconds.count do |seconds|
        next false if last_counted && seconds - last_counted <= MIN_GAP

        last_counted = seconds
        true
      end
    end

    def excluded?(name)
      EXCLUDED_NAMES.any? { |excluded| excluded.casecmp?(name) }
    end
  end
end
