# Load projections in batches. Instantiating a Member can itself sync a household expiration.
class FobExpirationReasons
  UNKNOWN = ['unrecorded', false].freeze

  def initialize(ids, now: Time.current)
    @members = members(ids)
    primary_ids = @members.values.filter_map do |m|
      key = m['groupName'].to_s
      BSON::ObjectId.from_string(key) if BSON::ObjectId.legal?(key)
    end.uniq
    @members.merge!(members(primary_ids - ids))
    @groups = Group.collection.find(groupName: { '$in' => primary_ids + primary_ids.map(&:to_s) })
      .projection(groupName: 1, expiry: 1).index_by { |g| g['groupName'].to_s }
    @history = {}
    @estimated = {}
    load_payments(@members.keys, now)
    load_changes(@members.keys)
    load_earned_terms(@members.keys)
  end

  def lookup(id, expiry, validity)
    member = @members[id]
    return UNKNOWN unless member

    key = member['groupName'].to_s
    if key != id.to_s && @groups.dig(key, 'expiry') == expiry
      primary = @members[BSON::ObjectId.from_string(key)]
      if primary && primary['expirationTime'] == expiry && primary['groupName'].to_s == key
        member = primary
        id = primary['_id']
        validity = primary['status']
      end
    end
    # Older "paid" records need the matching invoice to identify the payment method.
    recorded = member['expiration_reason'] if member['reason_expiry'] == expiry
    return [recorded, false] if recorded.present? && recorded != 'paid'
    event = @history[[id, expiry]]
    return [event.last, false] if event
    estimate = @estimated[[id, expiry]]
    if @earned_terms.include?([id, expiry])
      return estimate ? UNKNOWN : ['earned', true]
    end
    return UNKNOWN if estimate == 'unrecorded'
    return [estimate, true] if estimate

    return UNKNOWN if recorded == 'paid'

    subscribed = member['subscription'] || member['subscription_id'].present?
    return UNKNOWN if subscribed && @earned.include?(id)
    return ['earned', true] if @earned.include?(id)
    return ['subscription', true] if subscribed
    return ['nonmember', true] if validity == 'nonMember'

    UNKNOWN
  end

  private

  def members(ids)
    Member.collection.find(_id: { '$in' => ids }, merged_at: nil)
      .projection(groupName: 1, expirationTime: 1, status: 1, subscription: 1,
        subscription_id: 1, reason_expiry: 1, expiration_reason: 1).index_by { |m| m['_id'] }
  end

  def remember(id, expiry, at, reason)
    key = [id, expiry]
    return unless at && expiry
    @history[key] = [at, reason] if !@history.key?(key) || at > @history[key].first
  end

  def load_earned_terms(ids)
    active = EarnedMembership.active.where(:member_id.in => ids).pluck(:id, :member_id).to_h
    @earned = active.values.to_set
    @earned_terms = Set.new
    return if active.empty?

    # Mirror the shortest requirement used by EarnedMembership#get_shortest_term_end_time.
    requirements = EarnedMembership::Requirement.where(:earned_membership_id.in => active.keys)
      .pluck(:id, :earned_membership_id, :term_length).group_by(&:second)
      .values.map { |rows| rows.min_by(&:last) }.index_by(&:first)
    EarnedMembership::Term.where(:requirement_id.in => requirements.keys, satisfied: false)
      .pluck(:requirement_id, :start_date).each do |id, start|
        next unless start
        _, membership_id, months = requirements.fetch(id)
        @earned_terms << [active.fetch(membership_id), (start + months.months).to_i * 1000]
      end
  end

  def load_payments(ids, now)
    entries = MembershipPaidCreditEntry.where(:member_id.in => ids, action: 'application', :coverage_end.gt => now)
      .pluck(:member_id, :invoice_id, :coverage_end, :occurred_at, :estimated, :source_key)
    invoices = Invoice.where(:id.in => entries.map(&:second).compact.uniq)
      .only(:id, :subscription_id, :transaction_id, :membership_paid_confirmed_at,
        :membership_paid_reversed_at, :membership_paid_source_key).index_by(&:id)
    entries.each do |id, invoice_id, finish, at, estimated, key|
      invoice = invoices[invoice_id]
      expiry = (finish.to_r * 1000).round
      unless invoice
        # Legacy PayPal entries and deleted invoices do not establish either method.
        @estimated[[id, expiry]] ||= 'unrecorded'
        next
      end
      next if invoice.membership_paid_reversed_at
      next if invoice.membership_paid_source_key.present? && invoice.membership_paid_source_key != key

      reason = MembershipPaidCredit.expiration_reason(invoice)
      if estimated || (reason == 'cash_check' && !invoice.membership_paid_confirmed_at)
        @estimated[[id, expiry]] = reason
      else
        remember(id, expiry, at, reason)
      end
    end
  end

  def load_changes(ids)
    AuditLog.collection.find(subject_id: { '$in' => ids }, resource_type: 'Member',
      'field_changes.expirationTime' => { '$exists' => true },
      event_type: { '$in' => %w[earned_membership_renewed member_updated] })
      .projection(subject_id: 1, event_type: 1, actor_id: 1, created_at: 1, 'field_changes.expirationTime' => 1)
      .each do |log|
        change = log.dig('field_changes', 'expirationTime')
        next unless change && change.first != change.last
        earned = log['event_type'] == 'earned_membership_renewed'
        next unless earned || log['actor_id']

        remember(log['subject_id'], change.last, log['created_at'], earned ? 'earned' : 'legacy_manual')
      end
  end
end
