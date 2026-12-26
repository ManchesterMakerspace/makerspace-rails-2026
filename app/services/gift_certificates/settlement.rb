module GiftCertificates
  module Settlement
    module_function

    FAILED = %w[settlement_declined processor_declined failed voided gateway_rejected authorization_expired].freeze

    # Gateway callbacks and polling converge here. Validate identity before
    # accepting an order-id match, including after a lost checkout response.
    def observe!(number, sale)
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find(number)
        next gift if %w[failed refunded].include?(gift.status)
        unless matches?(gift, sale)
          next review!(gift, 'Sale details do not match the invoice')
        end
        if FAILED.include?(sale.status)
          next gift.status == 'pending' ? decline!(number) : review!(gift, 'Sale reversed after settlement')
        end

        gift.assign_attributes(transaction_id: sale.id, sale_reference: sale.id.upcase,
          sale_suffix: sale.id.last(5).upcase, purchased_at: sale.created_at, checked_at: Time.current)
        invoice = gift.invoice
        invoice.transaction_id = sale.id
        if sale.try(:refund_ids).present? && !%w[refunding review].include?(gift.status)
          invoice.save!
          next review!(gift, 'Refund detected at processor')
        end
        if sale.try(:disputes).present?
          invoice.save!
          next review!(gift, 'Dispute detected at processor')
        end

        if gift.status == 'pending' && sale.status == 'settled'
          at = Time.current
          invoice.update!(settled_at: at, settlement_processed_at: at)
          gift.update!(status: 'outstanding', settled_at: at)
          Events.record!(:purchased, actor: gift.purchaser, gift: gift)
          Events.queue!(gift, :ready, :purchase, :receipt, :treasurer_purchase)
        else
          invoice.save! if invoice.changed?
          gift.save!
        end
        gift
      end
    end

    def matches?(gift, sale)
      sale.id.present? && (!gift.transaction_id || gift.transaction_id == sale.id) &&
        sale.type == 'sale' && sale.order_id == gift.invoice_id.to_s &&
        sale.customer_details&.id == gift.customer_id &&
        sale.currency_iso_code == gift.currency && sale.amount.to_d == gift.amount
    end

    def decline!(number)
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find(number)
        if gift.status == 'pending'
          gift.update!(status: 'failed', checked_at: Time.current)
          Events.record!(:purchase_failed, actor: gift.purchaser, gift: gift, reason: 'Processor declined sale')
        end
        gift
      end
    end

    def review!(gift, reason)
      return gift if gift.status == 'refunded'
      if gift.review_reason == reason
        # Reconciliation visits the oldest checks first, even for unchanged reversals.
        gift.update!(checked_at: Time.current)
        return gift
      end
      event = gift.status == 'pending' ? :purchase_failed : :review_required
      gift.update!(status: gift.redeemed_at ? 'redeemed' : 'review', review_reason: reason, checked_at: Time.current)
      Events.record!(event, actor: gift.purchaser, gift: gift, reason: reason)
      gift
    end

    def flag!(number, reason)
      MembershipPaidCredit.transaction { review!(GiftCertificate.find(number), reason) }
    end

    def reconcile!(gift, gateway)
      sale = if gift.transaction_id
        gateway.transaction.find(gift.transaction_id)
      else
        # Search never re-submits a charge. Multiple matches require review.
        orders = gateway.transaction.search { |query| query.order_id.is(gift.invoice_id.to_s) }.take(2)
        return flag!(gift.id, 'Multiple sales for one invoice') if orders.size > 1
        return flag!(gift.id, 'No matching sale after one day') if orders.empty? && gift.created_at < 1.day.ago
        return gift.set(checked_at: Time.current) if orders.empty?
        orders.first
      end
      current = observe!(gift.id, sale)
      return unless matches?(current, sale)
      refunds = (Array(sale.refund_ids) + [current.refund_transaction_id]).compact.uniq
      return flag!(gift.id, 'Multiple refunds require review') if refunds.size > 1
      Refund.observe!(gift.id, gateway.transaction.find(refunds.first)) if refunds.one?
    end

    # Return true only when this notification belongs to a gift. Do not let a
    # matching gift order fall through to ordinary member + amount matching.
    def handle_notification(transaction)
      original = transaction.try(:refunded_transaction_id)
      if original.present?
        gift = GiftCertificate.find_by(transaction_id: original)
        return false unless gift
        Refund.observe!(gift.id, transaction)
      else
        order = transaction.try(:order_id).to_s
        gift = GiftCertificate.find_by(transaction_id: transaction.id) if transaction.id.present?
        gift ||= GiftCertificate.find_by(invoice_id: BSON::ObjectId.from_string(order)) if BSON::ObjectId.legal?(order)
        return false unless gift
        observe!(gift.id, transaction)
      end
      true
    end
  end
end
