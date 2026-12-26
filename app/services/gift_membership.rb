class GiftMembership
  HOUSEHOLD_ERROR = 'Gift certificates are only available for individual memberships.'.freeze

  def self.redeem!(member_id, actor:, attributes:, reference:)
    unless attributes.keys.map(&:to_s) == ['renew'] && GiftRedemption::TERMS.map(&:to_s).include?(attributes[:renew].to_s)
      raise Error::UnprocessableEntity.new('Choose a gift renewal of 1, 3, 6 or 12 months without other member changes.')
    end
    unless reference.is_a?(String) && reference.match?(/\A[A-Za-z0-9]{1,64}\z/)
      raise Error::UnprocessableEntity.new('Enter 1 to 64 letters or numbers for the gift certificate.')
    end

    if GiftCertificate.portal_reference?(reference)
      raise Error::UnprocessableEntity.new('Use the portal gift certificate option and the full redemption code.')
    end

    MembershipPaidCredit.transaction do
      member = locked_member(member_id)
      raise Error::UnprocessableEntity.new(HOUSEHOLD_ERROR) if household?(member)

      gift = GiftRedemption.claim!(reference.upcase, member: member, actor: actor, months: attributes[:renew].to_i)
      member.reactivate_for_payment!
      if member.delay_invoice_operation(:renew=)
        audit!(gift, member, 'membership_gift_certificate_held', member.expirationTime)
      else
        apply!(gift, member)
      end
      gift
    end
  end

  def self.apply_certificate!(certificate, actor)
    raise Error::Conflict.new unless MembershipPaidCredit.active?
    member = locked_member(certificate.member_id)
    raise Error::UnprocessableEntity.new(HOUSEHOLD_ERROR) if household?(member)
    raise Error::Forbidden.new unless GiftCertificates::Policy.recipient?(member)
    gift = GiftRedemption.create!(id: certificate.gift_redemption_id, gift_certificate_id: certificate.id,
      actor: actor, member: member, months: certificate.months)
    member.reactivate_for_payment!
    if member.delay_invoice_operation(:renew=)
      audit!(gift, member, 'membership_gift_certificate_held', member.expirationTime)
    else
      apply!(gift, member)
      certificate.applied_expiration_at = member.membership_expires_at
    end
    member
  end

  # Card assignment has already committed. A failed release must not make
  # the caller repeat the assignment or allow reuse of the certificate.
  def self.release_held!(member_id)
    GiftRedemption.held.where(member_id: member_id).order_by(created_at: :asc).pluck(:id).each do |id|
      MembershipPaidCredit.transaction do
        member = locked_member(member_id)
        gift = GiftRedemption.held.find_by(id: id, member_id: member.id)
        next unless gift && !member.delay_invoice_operation(:renew=)
        if gift.gift_certificate_id && %w[revoked suspended].include?(member.status)
          gift.update!(hold_reason: 'Member status requires staff review.')
          next
        end
        if household?(member)
          gift.update!(hold_reason: HOUSEHOLD_ERROR)
          next
        end
        member.reactivate_for_payment!
        apply!(gift, member)
        if gift.gift_certificate_id
          certificate = GiftCertificate.find(gift.gift_certificate_id)
          certificate.applied_expiration_at = member.membership_expires_at
          GiftCertificates::Events.queue!(certificate, :treasurer_application)
        end
      end
    rescue StandardError => error
      Rails.logger.error("[GiftMembership] release failed member_id=#{member_id} error=#{error.class}")
      GiftRedemption.held.where(id: id).set(hold_reason: 'Application failed. Staff must retry the held gift.')
    end
  end

  def self.locked_member(id)
    member = Member.find(id)
    raise Error::NotFound.new unless member
    raise Error::Conflict.new('Account deletion in progress.') if member.gift_deletion_started_at
    MembershipPaidCredit.track!(member)
    # CardManagement writes the same field before assigning the first fob.
    member.inc(card_operation_version: 1)
    member
  end

  def self.household?(member)
    member.household_role.present? || member.household_setup_needed?
  end

  def self.apply!(gift, member)
    previous = member.expirationTime
    member.pending_expiration_reason = GiftRedemption::REASON
    member.renew = gift.months
    gift.update!(applied_at: Time.current, hold_reason: nil)
    MembershipPaidCredit.credit_gift!(gift, previous)
    audit!(gift, member, 'membership_expiration_changed', previous)
    MembershipPaidCredit.after_commit { member.send_renewal_slack_message }
  ensure
    member.pending_expiration_reason = nil
  end

  def self.audit!(gift, member, event, previous)
    entry = Service::AuditLogger.log(log_type: 'member', event_type: event,
      actor: gift.actor, subject: member, resource_type: 'Member', resource_id: member.id,
      before_snapshot: { expirationTime: previous },
      after_snapshot: { expirationTime: member.expirationTime, reason: GiftRedemption::REASON,
        transaction_id: gift.id, months: gift.months, amount: format('%.2f', gift.amount), applied: gift.applied_at.present? },
      message_details: "Gift Certificate, #{gift.months} #{'month'.pluralize(gift.months)}, #{gift.applied_at ? 'redeemed' : 'held until first fob'}")
    raise Error::UnprocessableEntity.new('Could not record the gift certificate. Please retry.') unless entry
  end

  private_class_method :locked_member, :household?, :apply!, :audit!
end
