class Billing::GiftCertificatesController < AuthenticationController
  include GiftCertificateActions
  include BraintreeGateway

  def index
    render_gift_list(GiftCertificate.where(purchaser_id: current_member.id))
  end

  def options
    member = current_member
    if gift_params[:member_id].present?
      raise Error::Forbidden.new unless is_admin? || is_board_member?
      member = Member.find(gift_params[:member_id])
      raise Error::NotFound.new unless member
    end
    purchase = gift_params[:member_id].blank? && GiftCertificates::Policy.buyer?(member)
    quotes = purchase ? [1, 3].filter_map { |months| GiftCertificates::Policy.quote(months)&.except(:plan_id) } : []
    redemption = GiftCertificates::Policy.redemption_enabled?(current_member)
    render json: { options: quotes, canPurchase: purchase, redemptionEnabled: redemption,
      canRedeem: redemption && GiftCertificates::Policy.recipient?(member),
      subscriber: member.active_membership_subscription?, nextPaymentDate: next_payment(member) }
  end

  def create
    gift = GiftCertificates::Purchase.new(current_member, @gateway).call(
      months: gift_params[:months], payment_method_id: gift_params[:payment_method_id],
      price_version: gift_params[:price_version], request_id: gift_params[:request_id], ip: request.remote_ip)
    render json: gift_json(gift), status: :accepted
  end

  def pdf
    gift = GiftCertificate.where(purchaser_id: current_member.id).find_by(id: params[:id])
    raise Error::NotFound.new unless gift&.available?
    GiftCertificates::Policy.throttle!(current_member, request.remote_ip, :download)
    file = GiftCertificates::Printable.new(gift).render
    GiftCertificates::Events.record!(:downloaded, actor: current_member, gift: gift)
    send_data file, filename: "gift-#{gift.id}.pdf", type: 'application/pdf', disposition: 'attachment'
  end

  def redeem
    # Match the account shown in the confirmation even after a cookie
    # change in another tab. Redemption enforces equality with the session.
    redeem_for(gift_params[:member_id])
  end

  private

  def next_payment(member)
    return unless member.subscription_id.present?
    @gateway.subscription.find(member.subscription_id).next_billing_date
  rescue Braintree::BraintreeError, Timeout::Error
    nil
  end
end
