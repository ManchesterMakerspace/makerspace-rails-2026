module GiftCertificates
  module Policy
    module_function

    PLANS = { 1 => 'membership-one-month-recurring', 3 => 'membership-three-month-recurring' }.freeze

    def staff?(actor)
      %w[admin board_member].include?(actor&.role)
    end

    def redemption_enabled?(actor = nil)
      GiftCertificate.enabled? && (staff?(actor) || SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_REDEMPTION_ENABLED))
    end

    def buyer?(member)
      GiftCertificate.sales? && (staff?(member) || SystemConfig.enabled?(SystemConfig::GIFT_CERTIFICATE_PURCHASE_ENABLED)) &&
        %w[activeMember inactive].include?(member.status) &&
        !!member.is_allowed?(DefaultPermission::WHITELISTS[:billing])
    end

    def recipient?(member)
      %w[activeMember inactive pending nonMember].include?(member.status) &&
        (!%w[pending nonMember].include?(member.status) || member.member_contract_signed_date.present?) &&
        member.household_role.blank? && !member.household_setup_needed?
    end

    def plan_id(months)
      ENV.fetch("GIFT_CERTIFICATE_PLAN_#{months}", PLANS.fetch(months))
    end

    def quote(months)
      return unless PLANS.key?(months)
      plan = plan_id(months)
      return if plan.blank?
      options = InvoiceOption.where(plan_id: plan, resource_class: 'member', disabled: false,
        promotion_end_date: nil, quantity: months).limit(2).to_a
      return unless options.one? && !options.first.household_plan?
      cents = BigDecimal(options.first.amount.to_s) * 100
      return unless cents.positive? && cents.frac.zero?
      { months: months, amountCents: cents.to_i, currency: 'USD',
        priceVersion: Digest::SHA256.hexdigest([plan, months, cents.to_i].join('/')), plan_id: plan }
    end

    def validate_request!(id)
      return if id.is_a?(String) && id.match?(/\A[a-zA-Z0-9_-]{12,96}\z/)
      raise Error::UnprocessableEntity.new('A valid request identifier is required.')
    end

    # Fixed windows, scoped to both account and source. Do not use a submitted
    # certificate as a cache key or a way to lock a recipient out.
    def throttle!(member, ip, action)
      window = action == :purchase ? 3600 : 300
      bucket = Time.current.to_i / window
      limit = action == :purchase ? 6 : 12
      ["member:#{member.id}", "address:#{Digest::SHA256.hexdigest(ip.to_s)}"].each_with_index do |key, index|
        name = "gift:#{action}:#{key}:#{bucket}"
        count = REDIS.multi do |redis|
          redis.incr(name)
          redis.expire(name, window * 2)
        end.first
        if count > limit * (index.zero? ? 1 : 5)
          raise Error::TooManyRequests.new('Too many attempts. Please wait before trying again.')
        end
      end
    end
  end
end
