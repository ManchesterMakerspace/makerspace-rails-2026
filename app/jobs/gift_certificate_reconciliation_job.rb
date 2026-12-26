class GiftCertificateReconciliationJob < ApplicationJob
  def perform
    return unless GiftCertificate.enabled?
    gateway = Service::BraintreeGateway.connect_gateway
    # Rotate through unredeemed and recently redeemed sales to catch reversals
    # even on payment methods without a transaction webhook.
    due = GiftCertificate.any_of(
      { status: 'pending', :created_at.lt => 2.minutes.ago },
      { :status.in => %w[refund_requested refunding] },
      { status: 'review', :transaction_id.ne => nil },
      { status: 'outstanding', :checked_at.lt => 6.hours.ago },
      { status: 'redeemed', :redeemed_at.gte => 120.days.ago, :checked_at.lt => 1.day.ago })
    due.asc(:checked_at).limit(100).each do |gift|
      GiftCertificates::Settlement.reconcile!(gift, gateway)
    rescue StandardError => error
      gift.set(checked_at: Time.current)
      Rails.logger.error("Gift reconciliation failed id=#{gift.id} error=#{error.class}")
    end
    GiftCertificate.where(:'delivery_events.0'.exists => true).limit(100).pluck(:id).each do |number|
      GiftCertificateDeliveryJob.perform_later(number)
    end
  end
end
