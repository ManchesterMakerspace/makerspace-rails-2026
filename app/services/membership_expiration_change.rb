class MembershipExpirationChange
  REASONS = %w[manual complimentary class nonmember correction other].freeze

  def self.apply!(member, attributes, actor:, reason:, description:)
    renew = attributes.key?(:renew)
    if renew && !attributes[:renew].to_s.match?(/\A[1-9]\d*\z/)
      raise Error::UnprocessableEntity.new('Select a valid renewal term.')
    end
    explicit = attributes.key?(:expirationTime)
    if renew && explicit
      raise Error::UnprocessableEntity.new('Choose either a renewal term or an expiration date.')
    end
    if explicit && !attributes[:expirationTime].nil? && !attributes[:expirationTime].to_s.match?(/\A-?\d+\z/)
      raise Error::UnprocessableEntity.new('Select a valid expiration date.')
    end
    old = member.expirationTime
    return member.update!(attributes) unless renew || (explicit && attributes[:expirationTime].presence&.to_i != old)

    unless REASONS.include?(reason)
      raise Error::UnprocessableEntity.new('Select a renewal reason. Reload the form if the field is missing.')
    end
    if reason == 'other' && (!description.is_a?(String) || description.strip.empty?)
      raise Error::UnprocessableEntity.new('Describe the reason for choosing Other.')
    end

    MembershipPaidCredit.transaction(attempts: 1) do
      member.pending_expiration_reason = reason
      member.update!(attributes)
      details = { expirationTime: member.expirationTime, reason: reason }
      details[:description] = description.strip if reason == 'other'
      entry = Service::AuditLogger.log(log_type: 'member', event_type: 'membership_expiration_changed',
        actor: actor, subject: member, resource_type: 'Member', resource_id: member.id,
        before_snapshot: { expirationTime: old }, after_snapshot: details)
      raise Error::UnprocessableEntity.new('Could not record the change. No changes were saved.') unless entry
    ensure
      member.pending_expiration_reason = nil
    end
  end
end
