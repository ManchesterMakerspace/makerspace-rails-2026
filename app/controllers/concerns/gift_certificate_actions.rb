module GiftCertificateActions
  extend ActiveSupport::Concern

  included do
    before_action :require_gift_certificates
  end

  private

  def require_gift_certificates
    raise Error::NotFound.new unless GiftCertificate.enabled?
    raise Error::Forbidden.new if %w[suspended revoked].include?(current_member.status)
    response.set_header('Cache-Control', 'private, no-store')
  end

  def gift_params
    @gift_params ||= params.transform_keys(&:underscore).permit(
      :member_id, :purchaser_id, :index, :status, :from, :to, :page, :per_page,
      :months, :payment_method_id, :price_version, :code, :request_id, :reason)
  end

  def render_gift_list(scope, staff: false)
    page = gift_params[:page].to_i.clamp(1, 100_000)
    limit = (gift_params[:per_page].presence || 25).to_i.clamp(1, 100)
    offset = (page - 1) * limit
    return render_purchase_history(scope, offset, limit) unless staff

    response.set_header('Total-Items', scope.count.to_s)
    response.set_header('Available-Items', scope.and({ status: 'outstanding' }).count.to_s)
    gifts = scope.order_by(_id: :desc).skip(offset).limit(limit).includes(:purchaser, :member).to_a
    credits = GiftRedemption.in(id: gifts.filter_map(&:gift_redemption_id)).index_by(&:id)
    render json: gifts.map { |gift| gift_json(gift, staff: true, credit: credits[gift.gift_redemption_id]) }, adapter: nil
  end

  def render_purchase_history(scope, offset, limit)
    # Count the same purchaser's full history while paging by the date shown on each card.
    result = GiftCertificate.collection.aggregate([
      { '$match' => scope.selector },
      { '$facet' => {
        'counts' => [{ '$group' => { '_id' => '$status', 'count' => { '$sum' => 1 } } }],
        'gifts' => [
          { '$addFields' => { 'history_date' => { '$ifNull' => ['$purchased_at', '$created_at'] } } },
          { '$sort' => { 'history_date' => -1, '_id' => -1 } },
          { '$skip' => offset }, { '$limit' => limit }
        ]
      } }
    ]).first
    counts = result.fetch('counts').to_h { |row| [row.fetch('_id'), row.fetch('count')] }
    response.set_header('Total-Items', counts.values.sum.to_s)
    response.set_header('Gift-Status-Counts', counts.to_json)
    gifts = result.fetch('gifts').map { |row| GiftCertificate.instantiate(row.except('history_date')) }
    render json: gifts.map { |gift| gift_json(gift) }, adapter: nil
  end

  def gift_json(gift, staff: false, claim: false, credit: nil)
    owner = current_member.id == gift.purchaser_id && !staff && !claim
    result = {
      id: gift.id, months: gift.months, amountCents: gift.amount_cents, currency: gift.currency,
      status: gift.status, createdAt: gift.created_at, purchasedAt: gift.purchased_at,
      settledAt: gift.settled_at, redeemedAt: gift.redeemed_at,
      canDownload: owner && gift.available?, canRequestRefund: owner && gift.available?,
      canRefund: staff && (gift.available? || gift.status == 'refund_requested'),
      canDenyRefund: staff && gift.status == 'refund_requested'
    }
    if owner || staff
      result.merge!(invoiceId: gift.invoice_id.to_s, transactionId: gift.transaction_id)
    end
    if staff
      result.merge!(purchaserId: gift.purchaser_id.to_s, purchaserName: gift.purchaser&.fullname,
        memberId: gift.member_id&.to_s, memberName: gift.member&.fullname, reviewReason: gift.review_reason)
    end
    if gift.redeemed_at && (staff || claim)
      state = if credit&.applied_at
        'applied'
      elsif credit.nil? || credit.hold_reason.present?
        'review'
      else
        'held'
      end
      result.merge!(applicationState: state, expirationTime: gift.member&.expirationTime)
    end
    result
  end

  def redeem_for(member_id, assisted: false)
    gift = GiftCertificates::Redemption.call(actor: current_member, recipient_id: member_id,
      code: gift_params[:code], request_id: gift_params[:request_id], ip: request.remote_ip, assisted: assisted)
    render json: gift_json(gift, staff: assisted, claim: true, credit: GiftRedemption.find(gift.gift_redemption_id))
  end
end
