class ActiveFobs
  ZONE = ActiveSupport::TimeZone['America/New_York']

  def initialize(now = Time.current)
    @now = now
    @cards = Card.where(:validity.in => %w[activeMember nonMember], :expiry.gt => (now.to_r * 1000).floor)
  end

  def holders(value)
    raise ArgumentError unless value.is_a?(String) && value.match?(/\A\d{4}-\d{2}-\d{2}\z/)

    date = Date.iso8601(value)
    start = ZONE.local(date.year, date.month, date.day)
    @cards.where(:expiry.gte => start.to_i * 1000, :expiry.lt => start.tomorrow.to_i * 1000).distinct(:member_id)
  rescue ArgumentError
    raise Error::UnprocessableEntity.new('Select a valid fob expiration date (YYYY-MM-DD).')
  end

  def snapshot
    cards = @cards.pluck(:member_id, :expiry, :validity)
    evidence = FobExpirationReasons.new(cards.map(&:first).compact.uniq, now: @now)
    reasons = {}
    dates = {}
    cards.each do |id, expiry, validity|
      day = ZONE.at(expiry / 1000).to_date.iso8601
      point = dates[day] ||= { date: day, activeMember: 0, nonMember: 0 }
      point[validity.to_sym] += 1
      reason, estimated = evidence.lookup(id, expiry, validity)
      bar = reasons[reason] ||= { reason: reason, count: 0, estimated: 0 }
      bar[:count] += 1
      bar[:estimated] += 1 if estimated
    end
    { asOf: @now.iso8601(3), total: cards.size,
      reasons: reasons.values.sort_by { |bar| [-bar[:count], bar[:reason]] },
      dates: dates.sort.map(&:last) }
  end
end
