module GiftCertificates
  module Refund
    module_function

    def request!(number, actor)
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find(number)
        raise Error::Forbidden.new unless gift.purchaser_id == actor.id
        next gift if gift.status == 'refund_requested'
        require_available!(gift)
        gift.update!(status: 'refund_requested', refund_requested_at: Time.current)
        gift.invoice.update!(refund_requested: gift.refund_requested_at)
        Events.record!(:refund_requested, actor: actor, gift: gift)
        Events.queue!(gift, :refund_request, :refund_alert)
        gift
      end
    end

    def deny!(number, actor, reason)
      unless reason.is_a?(String) && reason.strip.length.between?(1, 240) && !reason.delete(' -').match?(/[0-9]{14}/)
        raise Error::UnprocessableEntity.new('Enter a brief reason without the redemption code.')
      end
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find(number)
        raise Error::NotFound.new unless gift
        require_available!(gift, review: true)
        raise Error::Conflict.new('There is no open refund request.') unless gift.status == 'refund_requested'
        gift.invoice.update!(refund_requested: nil)
        gift.update!(status: 'outstanding', refund_requested_at: nil, refund_decided_at: Time.current,
          refund_reviewer_id: actor.id)
        Events.record!(:refund_denied, actor: actor, gift: gift, reason: reason.strip)
        gift
      end
    end

    def require_available!(gift, review: false)
      if (gift.available? || (review && gift.status == 'refund_requested')) &&
          !gift.redeemed_at && !gift.review_reason && !gift.refund_transaction_id &&
          gift.invoice.settled && !gift.invoice.refunded && !gift.invoice.dispute_requested
        return
      end
      raise Error::UnprocessableEntity.new('This gift certificate cannot be refunded.')
    end

    def issue!(number, actor, gateway)
      gift = MembershipPaidCredit.transaction do
        current = GiftCertificate.find(number)
        require_available!(current, review: true)
        current.update!(status: 'refunding', refund_reviewer_id: actor.id, refund_decided_at: Time.current)
        Events.record!(:refund_started, actor: actor, gift: current)
        current
      end
      begin
        result = gateway.transaction.refund(gift.transaction_id)
        if result.success?
          observe!(number, result.transaction)
        else
          Settlement.flag!(number, 'Refund rejected by processor')
          raise Error::UnprocessableEntity.new('Refund failed. The certificate remains frozen for review.')
        end
      rescue Error::CustomError
        raise
      rescue StandardError
        Settlement.flag!(number, 'Confirm refund outcome with processor')
        raise Error::Conflict.new('Check refund status before another attempt.')
      end
    end

    def observe!(number, refund)
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find(number)
        next gift if gift.status == 'refunded'
        if gift.redeemed_at || refund.refunded_transaction_id != gift.transaction_id ||
            refund.amount.to_d != gift.amount || refund.currency_iso_code != gift.currency ||
            (gift.refund_transaction_id && gift.refund_transaction_id != refund.id)
          next Settlement.review!(gift, 'Unexpected refund requires investigation')
        end
        gift.refund_transaction_id = refund.id
        if refund.status == 'settled'
          gift.invoice.update!(refunded: true)
          gift.update!(status: 'refunded', refunded_at: Time.current)
          Events.record!(:refunded, actor: (Member.find(gift.refund_reviewer_id) if gift.refund_reviewer_id) || gift.purchaser, gift: gift)
          Events.queue!(gift, :refund_receipt)
        elsif Settlement::FAILED.include?(refund.status)
          Settlement.review!(gift, 'Refund unsuccessful at processor')
        else
          gift.update!(status: 'refunding')
        end
        gift
      end
    end
  end
end
