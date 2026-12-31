class GiftTransaction
  STATUSES = %w[redeemed held].freeze

  def self.present(gift)
    { id: gift.id, source: 'gift_certificate', createdAt: gift.created_at,
      memberId: gift.member_id.to_s, memberName: gift.member&.fullname.to_s,
      customerDetails: {}, disputes: [], recurring: false, refundIds: [],
      paymentMethodDetails: { type: 'gift_certificate' },
      months: gift.months, amount: format('%.2f', gift.amount), discountAmount: '0.00', discounts: [],
      status: gift.applied_at ? 'redeemed' : 'held', holdReason: gift.hold_reason }
  end

  def self.list(member, filters, limit)
    return [] if filters[:discount_id].present? || filters[:payment_method_token].present?
    return [] if filters[:refund].to_s == 'true' || filters[:type].present?
    return [] if filters[:min_amount].to_f.positive? || filters[:max_amount].to_f.negative?

    scope = GiftRedemption.all
    scope = scope.where(member_id: member.id) if member
    if filters[:transaction_status].present?
      selected = filters[:transaction_status] & STATUSES
      return [] if selected.empty?
      scope = scope.held if selected == ['held']
      scope = scope.where(:applied_at.ne => nil) if selected == ['redeemed']
    end
    scope = scope.where(:created_at.gte => timestamp(filters[:start_date])) if filters[:start_date].present?
    scope = scope.where(:created_at.lte => timestamp(filters[:end_date])) if filters[:end_date].present?
    scope.order_by(created_at: :desc).limit(limit).includes(:member).to_a
  rescue ArgumentError
    raise Error::UnprocessableEntity.new('Enter a valid transaction date.')
  end

  def self.timestamp(value)
    value.is_a?(Time) ? value : Time.parse(value)
  end
  private_class_method :timestamp
end
