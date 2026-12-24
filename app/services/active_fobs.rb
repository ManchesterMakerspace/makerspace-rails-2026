class ActiveFobs
  ZONE = ActiveSupport::TimeZone['America/New_York']

  def initialize(now = Time.current)
    @now = now
    @cards = Card.where(:validity.in => %w[activeMember nonMember], :expiry.gt => (now.to_r * 1000).floor)
  end

  REASONS = (MembershipExpirationChange::REASONS +
    %w[subscription braintree_prepaid cash_check gift_certificate earned legacy_manual unrecorded]).freeze

  def holders(date = nil, reason: nil)
    scope = date.nil? ? @cards : expiring_on(date)
    return scope.distinct(:member_id) if reason.nil?

    raise Error::UnprocessableEntity.new('Select a valid active fob reason.') unless REASONS.include?(reason)

    ids = Set.new
    each_fob(scope) do |id, _, _, category, _|
      ids << id if id && category == reason
    end
    ids.to_a
  end

  def snapshot
    reasons = {}
    dates = {}
    total = each_fob(@cards) do |_, expiry, validity, reason, estimated|
      day = ZONE.at(expiry / 1000).to_date.iso8601
      point = dates[day] ||= { date: day, activeMember: 0, nonMember: 0 }
      point[validity.to_sym] += 1
      bar = reasons[reason] ||= { reason: reason, count: 0, estimated: 0 }
      bar[:count] += 1
      bar[:estimated] += 1 if estimated
    end
    { asOf: @now.iso8601(3), total: total,
      reasons: reasons.values.sort_by { |bar| [-bar[:count], bar[:reason]] },
      dates: dates.sort.map(&:last) }
  end

  private

  def expiring_on(value)
    raise ArgumentError unless value.is_a?(String) && value.match?(/\A\d{4}-\d{2}-\d{2}\z/)

    date = Date.iso8601(value)
    start = ZONE.local(date.year, date.month, date.day)
    @cards.where(:expiry.gte => start.to_i * 1000, :expiry.lt => start.tomorrow.to_i * 1000)
  rescue ArgumentError
    raise Error::UnprocessableEntity.new('Select a valid fob expiration date (YYYY-MM-DD).')
  end

  def each_fob(scope)
    cards = scope.pluck(:member_id, :expiry, :validity)
    evidence = FobExpirationReasons.new(cards.map(&:first).compact.uniq, now: @now)
    cards.each do |id, expiry, validity|
      reason, estimated = evidence.lookup(id, expiry, validity)
      yield id, expiry, validity, reason, estimated
    end
    cards.size
  end
end
