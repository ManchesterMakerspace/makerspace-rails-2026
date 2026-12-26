module GiftCertificates
  module Events
    module_function

    # Store successes in the same transaction as the business change. Failures
    # are recorded by the caller after rollback. Never pass params or codes.
    def record!(event, actor:, gift: nil, subject: nil, reason: nil)
      subject ||= gift&.purchaser || actor
      snapshot = { certificate_number: gift&.id, status: gift&.status,
        months: gift&.months, amount_cents: gift&.amount_cents, reason: reason }.compact
      entry = Service::AuditLogger.log(log_type: 'member', event_type: "gift_certificate_#{event}",
        actor: actor, subject: subject, resource_type: gift ? 'Invoice' : 'Member',
        resource_id: gift&.invoice_id || actor.id, after_snapshot: snapshot,
        message_details: ["Gift certificate", gift&.id, event.to_s.humanize, reason].compact.join(' · '))
      raise Error::UnprocessableEntity.new('Unable to record this gift certificate action.') unless entry
    end

    def queue!(gift, *events)
      gift.update!(delivery_events: gift.delivery_events | events.map(&:to_s))
      number = gift.id
      MembershipPaidCredit.after_commit do
        GiftCertificateDeliveryJob.perform_later(number)
      rescue StandardError => error
        # The scheduled job retries pending work if the queue is unavailable.
        Rails.logger.warn("Gift delivery pending id=#{number} error=#{error.class}")
      end
    end

    def failed(event, actor, error, gift: nil, subject: nil, reason: nil)
      record!("#{event}_failed", actor: actor, gift: gift, subject: subject, reason: reason || error.class.name)
    rescue StandardError => logging_error
      Rails.logger.error("Gift audit failed event=#{event} actor=#{actor.id} error=#{logging_error.class}")
    end
  end
end
