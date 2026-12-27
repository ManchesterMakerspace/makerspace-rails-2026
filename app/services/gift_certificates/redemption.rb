module GiftCertificates
  class Redemption
    UNAVAILABLE = 'This gift certificate is unavailable. Check the code or contact staff.'.freeze

    def self.call(actor:, recipient_id:, code:, request_id:, ip:, assisted: false)
      raise Error::Forbidden.new unless Policy.redemption_enabled?(actor)
      raise Error::Forbidden.new if assisted && !Policy.staff?(actor)
      raise Error::Forbidden.new unless assisted || recipient_id.to_s == actor.id.to_s
      Policy.validate_request!(request_id)
      if Readiness.new.redemption_blockers.any?
        raise Error::UnprocessableEntity.new('Gift redemption is temporarily unavailable.')
      end
      Policy.throttle!(actor, ip, :redeem)
      reason = 'Invalid checksum'
      raise Error::UnprocessableEntity.new(UNAVAILABLE) unless Code.valid?(code)
      reason = nil
      raise Error::UnprocessableEntity.new('Choose a valid recipient.') unless BSON::ObjectId.legal?(recipient_id.to_s)
      digest = Code.digest(code)
      number = nil
      MembershipPaidCredit.transaction do
        gift = GiftCertificate.find_by(code_digest: digest)
        number = gift&.id
        reason = gift ? "Certificate #{gift.status}" : 'Unknown certificate'
        if gift && gift.status == 'redeemed' && gift.redemption_request_id == request_id &&
            gift.member_id.to_s == recipient_id.to_s && gift.redeemed_by_id == actor.id
          next gift
        end
        raise Error::UnprocessableEntity.new(UNAVAILABLE) unless gift&.available?
        reason = 'Payment unavailable'
        invoice = gift.invoice
        unless invoice&.settled && invoice.transaction_id == gift.transaction_id &&
            !invoice.refunded && !invoice.refund_requested && !invoice.dispute_requested
          raise Error::UnprocessableEntity.new(UNAVAILABLE)
        end

        # MongoDB will abort and retry a conflicting transaction on this same
        # document. The credit and the winning transition share the session.
        reason = nil
        credit_id = "GIFT-GC-#{gift.id}"
        gift.update!(status: 'redeemed', redeemed_at: Time.current, member_id: recipient_id,
          redeemed_by_id: actor.id, redemption_channel: assisted ? 'staff' : 'member',
          redemption_request_id: request_id, gift_redemption_id: credit_id)
        member = GiftMembership.apply_certificate!(gift, actor)
        Events.record!(:redeemed, actor: actor, subject: member, gift: gift)
        Events.queue!(gift, :redemption, gift.applied_expiration_at ? :treasurer_redemption : :treasurer_held)
        gift
      end
    rescue StandardError => error
      # Read the committed state after rollback. Never retain a failed
      # transaction's in-memory claim or include the code in the audit.
      subject = Member.find(recipient_id) if assisted && BSON::ObjectId.legal?(recipient_id.to_s)
      Events.failed(:redemption, actor, error, gift: (GiftCertificate.find(number) if number),
        subject: subject || actor, reason: reason)
      raise
    end
  end
end
