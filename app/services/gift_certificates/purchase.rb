module GiftCertificates
  class Purchase
    def initialize(buyer, gateway = nil)
      @buyer = buyer
      @gateway = gateway
    end

    def call(months:, payment_method_id:, price_version:, request_id:, ip:)
      raise Error::Forbidden.new unless Policy.buyer?(@buyer)
      Policy.validate_request!(request_id)
      unless payment_method_id.is_a?(String) && payment_method_id.present? && @buyer.customer_id.present?
        raise Error::UnprocessableEntity.new('Choose a saved payment method.')
      end
      fingerprint = purchase_fingerprint(months, payment_method_id, price_version)
      lookup = { purchaser_id: @buyer.id, purchase_request_id: request_id }
      previous = GiftCertificate.find_by(lookup)
      return replay(previous, fingerprint) if previous

      readiness = Readiness.new
      if readiness.purchase_blockers.any?
        raise Error::UnprocessableEntity.new('Gift purchases are temporarily unavailable.')
      end
      Policy.throttle!(@buyer, ip, :purchase)
      quote = readiness.quotes[months]
      unless quote && quote[:priceVersion] == price_version
        raise Error::Conflict.new('Pricing has changed. Refresh and confirm the new price.')
      end
      @gateway ||= Service::BraintreeGateway.connect_gateway
      BraintreeService::PaymentMethod.find_payment_method_for_customer(@gateway, payment_method_id, @buyer.customer_id)
      gift = reserve!(lookup, fingerprint, quote)
      return replay(GiftCertificate.find_by(lookup), fingerprint) unless gift

      # Only the request that committed a NEW reservation can reach the gateway.
      # The processor call is never inside a retryable database transaction.
      submit!(gift, payment_method_id)
    rescue StandardError => error
      Events.failed(:purchase, @buyer, error)
      raise
    end

    private

    # A retry can still read an order reserved before a pricing or index
    # outage. Always verify the original request before returning that order.
    def purchase_fingerprint(months, payment_method_id, price_version)
      Code.digest([months, payment_method_id, price_version].to_json)
    rescue KeyError, ArgumentError
      raise Error::UnprocessableEntity.new('Gift purchases are temporarily unavailable.')
    end

    def replay(gift, fingerprint)
      unless gift && gift.purchase_fingerprint == fingerprint
        raise Error::Conflict.new('Start a new purchase after changing payment details.')
      end
      gift
    end

    def reserve!(lookup, fingerprint, quote)
      attempts = 0
      begin
        attempts += 1
        code = Code.protect(Code.generate)
        MembershipPaidCredit.transaction do
          next nil if GiftCertificate.where(lookup).exists?
          buyer = Member.find(@buyer.id)
          unless buyer && !buyer.gift_deletion_started_at && Policy.buyer?(buyer) && buyer.customer_id == @buyer.customer_id
            raise Error::Forbidden.new
          end
          buyer.inc(card_operation_version: 1)
          number = Counter.next_sequence_id('giftcertificate') + 1000
          invoice = Invoice.new(name: "Gift Certificate ##{number}", description: "#{quote[:months]} month membership gift",
            due_date: Time.current, amount: BigDecimal(quote[:amountCents].to_s) / 100, quantity: quote[:months],
            member_id: @buyer.id, resource_class: 'gift_certificate', resource_id: number.to_s)
          invoice.issuing_gift = true
          invoice.save!
          gift = GiftCertificate.create!(lookup.merge(code).merge(id: number, invoice_id: invoice.id,
            months: quote[:months], amount_cents: quote[:amountCents], price_plan_id: quote[:plan_id],
            authorized_by: SystemConfig.gift_certificate_authorized_by,
            purchase_fingerprint: fingerprint, customer_id: @buyer.customer_id))
          Events.record!(:purchase_pending, actor: @buyer, gift: gift)
          gift
        end
      rescue Error::Conflict
        return nil if GiftCertificate.where(lookup).exists?
        retry if attempts < 4
        raise
      end
    end

    def submit!(gift, token)
      result = @gateway.transaction.sale(amount: gift.amount, payment_method_token: token,
        order_id: gift.invoice_id.to_s, options: { submit_for_settlement: true })
      if result.success?
        Settlement.observe!(gift.id, result.transaction)
      else
        Settlement.decline!(gift.id)
      end
    rescue StandardError => error
      # A timeout can occur after the processor accepted the sale. Look it
      # up by order ID. Returning this same order prevents blind retries.
      Events.record!(:purchase_uncertain, actor: @buyer, gift: gift, reason: error.class.name)
      gift.reload
    end
  end
end
