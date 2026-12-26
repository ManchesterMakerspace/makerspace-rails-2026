module PortalGiftHelpers
  def enable_portal_gifts
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('GIFT_CERTIFICATES_ENABLED').and_return('true')
    allow(ENV).to receive(:fetch).and_call_original
    %w[LOOKUP ENCRYPTION].each do |key|
      allow(ENV).to receive(:fetch).with("GIFT_CERTIFICATE_#{key}_KEY").and_return(Base64.strict_encode64(SecureRandom.random_bytes(32)))
    end
    GiftCertificate.create_indexes
    GiftRedemption.create_indexes
    SystemConfig::GIFT_CERTIFICATE_FLAGS.each { |key| SystemConfig.set(key, true) }
    allow(GiftCertificateDeliveryJob).to receive(:perform_later)
    allow(Service::BraintreeGateway).to receive(:connect_gateway).and_return(gateway)
    allow(BraintreeService::PaymentMethod).to receive(:find_payment_method_for_customer).and_return(true)
  end

  def gateway
    @gateway ||= double('gateway', transaction: double('transactions'))
  end

  def sale_for(gift, status = 'settled')
    double('sale', status: status, order_id: gift.invoice_id.to_s, customer_details: double(id: gift.customer_id),
      type: 'sale', id: "sale#{gift.id}", currency_iso_code: 'USD', amount: gift.amount, created_at: Time.current,
      disputes: [], refund_ids: [], refunded_transaction_id: nil)
  end

  def purchase_args
    { months: 1, paymentMethodId: 'owned', requestId: SecureRandom.uuid,
      priceVersion: GiftCertificates::Policy.quote(1).fetch(:priceVersion) }
  end

  def buy_gift(buyer, status = 'settled')
    allow(gateway.transaction).to receive(:sale) do |args|
      gift = GiftCertificate.find_by(invoice_id: args.fetch(:order_id))
      double(success?: true, transaction: sale_for(gift, status))
    end
    GiftCertificates::Purchase.new(buyer, gateway).call(**purchase_args.transform_keys { |k| k.to_s.underscore.to_sym },
      ip: buyer.id.to_s)
  end
end
