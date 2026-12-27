class Admin::Billing::GiftCertificatesController < Admin::BillingController
  include GiftCertificateActions
  skip_before_action :init_gateway

  def index
    scope = case gift_params[:status]
    when nil, '', 'outstanding' then GiftCertificate.unclaimed
    when 'all' then GiftCertificate.all
    when *GiftCertificate::STATES then GiftCertificate.where(status: gift_params[:status])
    else raise Error::UnprocessableEntity.new('Invalid certificate status.')
    end
    scope = scope.where(id: gift_params[:index]) if gift_params[:index].present?
    %i[purchaser_id member_id].each do |key|
      scope = scope.where(key => gift_params[key]) if gift_params[key].present?
    end
    if gift_params[:from].present?
      scope = scope.where(:created_at.gte => Date.iso8601(gift_params[:from]).in_time_zone)
    end
    if gift_params[:to].present?
      scope = scope.where(:created_at.lt => Date.iso8601(gift_params[:to]).next_day.in_time_zone)
    end
    render_gift_list(scope, staff: true)
  rescue Date::Error
    raise Error::UnprocessableEntity.new('Enter valid dates.')
  end

  def redeem
    redeem_for(gift_params[:member_id], assisted: true)
  end

  def deny_refund
    gift = GiftCertificates::Refund.deny!(params[:id], current_member, gift_params[:reason])
    render json: gift_json(gift, staff: true)
  end
end
