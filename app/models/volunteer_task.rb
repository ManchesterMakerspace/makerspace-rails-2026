class VolunteerTask
  prepend FixTicketBounty
  include Mongoid::Document
  include VolunteerFeedSource
  updates_volunteer_feed :bounties, *%w[parent_task_id task_number title description credit_value status shop_id prerequisite_tool_ids ticket_id claimed_at next_available day_of_week]
  include SanitizesUserInput
  include Mongoid::Timestamps
  include Service::SlackConnector

  store_in collection: 'volunteer_tasks'

  # Task details
  field :task_number,  type: Integer               # auto-assigned sequential ID
  field :title,        type: String
  field :description,  type: String
  field :credit_value, type: Float, default: 1.0

  # Optional shop association
  field :shop_id,      type: BSON::ObjectId, default: nil
  field :ticket_id, type: FixTicketId
  field :prerequisite_tool_ids, type: Array, default: []
  field :affected_tool_ids, type: Array, default: []

  # Lifecycle status
  # available  — posted, open for claiming
  # claimed    — a member has claimed it, pending completion
  # pending    — completed by member, awaiting admin/RM verification
  # completed  — verified and credit issued
  # cancelled  — removed from the board
  # denied     — child task (reusable/repeatable/recurring) was rejected/released; terminal
  # reusable   — can be claimed by any member once; original stays untouched, child task created
  # repeatable — like reusable but the same member may claim it multiple times
  # recurring  — like repeatable; also carries a recurrence interval (days field).
  #              The parent stays recurring. New claims reopen on its Eastern next_available date.
  field :status,         type: String, default: 'available'

  # Recurrence interval in days (recurring tasks only)
  field :days,           type: Integer, default: nil

  # Optional Eastern weekday for new claims on multi-use parent tasks (0 = Sunday).
  field :day_of_week,    type: Integer, default: nil

  # Date after which a recurring task is claimable again (set on the parent)
  field :next_available, type: Date,    default: nil

  # Parent task reference — present on child tasks created for reusable/repeatable/recurring
  field :parent_task_id, type: BSON::ObjectId, default: nil

  field :created_by_id,    type: BSON::ObjectId
  field :claimed_by_id,    type: BSON::ObjectId, default: nil
  field :claimed_at,       type: Time,            default: nil
  field :completed_at,     type: Time,            default: nil
  field :verified_by_id,   type: BSON::ObjectId,  default: nil
  field :rejection_reason, type: String,           default: nil
  field :approval_notification, type: Hash, default: {}
  field :approval_notification_history, type: Array, default: []
  field :claimant_reminders, type: Array, default: []
  field :approver_notifications, type: Hash, default: {}

  SINGLE_USE_STATUSES = %w[available claimed pending completed cancelled denied].freeze
  MULTI_USE_STATUSES  = %w[reusable repeatable recurring].freeze
  VALID_STATUSES      = (SINGLE_USE_STATUSES + MULTI_USE_STATUSES).freeze

  validates :title,        presence: true
  validates :description,  presence: true
  validates :credit_value, numericality: { greater_than: 0 }
  validate do
    errors.add(:credit_value, 'must be finite') if credit_value && !credit_value.finite?
  end
  validates_inclusion_of :status, in: VALID_STATUSES
  validates :days, numericality: { only_integer: true, greater_than: 0 }, allow_nil: true
  SUNDAY_OR_MONDAY = 7
  validates :day_of_week, inclusion: { in: 0..SUNDAY_OR_MONDAY }, allow_nil: true
  validate do
    errors.add(:day_of_week, 'must be a whole number from 0 through 7') if @invalid_day_of_week
    if day_of_week == SUNDAY_OR_MONDAY && status != 'recurring' && (day_of_week_changed? || MULTI_USE_STATUSES.include?(status))
      errors.add(:day_of_week, 'Sunday or Monday is only available for recurring tasks')
    end
  end

  validate :days_required_for_recurring
  before_validation :round_credit_value, if: :credit_value_changed?
  validate :credit_value_within_max, on: :create
  validate :prerequisites_belong_to_shop
  validate :affected_tools_belong_to_shop, if: -> { new_record? || affected_tool_ids_changed? || shop_id_changed? }

  before_create :assign_task_number
  around_destroy :retire_reminders_before_destruction, if: -> { persisted? && ticket_id.blank? }

  index({ status: 1 })
  index({ status: 1, completed_at: 1 })
  index({ status: 1, claimed_at: 1 })
  index({ claimed_by_id: 1 })
  index({ parent_task_id: 1 })
  index({ shop_id: 1 })
  index({ task_number: 1 }, { unique: true })

  # ── Scopes ────────────────────────────────────────────────────────────────

  scope :available, -> { where(status: 'available') }
  scope :active,    -> { where(:status.in => %w[available claimed pending reusable repeatable recurring]) }

  # Weekday filtering affects new claims on multi-use parents only. Existing
  # child claims keep their lifecycle regardless of the parent's current day.
  scope :claimable, ->(today = business_date) {
    any_of(
      { :status.in => %w[available reusable repeatable] },
      { status: 'recurring', :next_available.lte => today },
      { status: 'recurring', next_available: nil }
    ).and('$or' => [
      { :status.nin => MULTI_USE_STATUSES },
      { :parent_task_id.ne => nil },
      { day_of_week: nil },
      { :day_of_week.in => matching_weekdays(today) }
    ])
  }

  # ── Settings ──────────────────────────────────────────────────────────────

  def self.max_credit_value
    (SystemConfig.get('volunteer_task_max_credit') ||
      ENV.fetch('VOLUNTEER_TASK_MAX_CREDIT', 2.0)).to_f
  end

  def self.ticket_bounty_max_credit
    (SystemConfig.get('ticket_bounty_max_credit') || '2.0').to_f
  end

  def self.find_by_number(number)
    find_by(task_number: number.to_i)
  end

  def self.business_date(time: Time.current)
    time.in_time_zone('America/New_York').to_date
  end

  def self.matching_weekdays(date)
    date.sunday? || date.monday? ? [date.wday, SUNDAY_OR_MONDAY] : [date.wday]
  end

  def day_of_week=(value)
    candidate = value.is_a?(String) ? value.strip : value
    blank = candidate.nil? || candidate == ''
    valid = blank || (candidate.is_a?(Integer) && (0..SUNDAY_OR_MONDAY).cover?(candidate)) ||
      (candidate.is_a?(String) && candidate.match?(/\A[0-7]\z/))
    # Validate before Mongoid's Integer coercion can silently truncate fractions.
    @invalid_day_of_week = !valid
    write_attribute(:day_of_week, valid && !blank ? candidate : nil)
  end

  # ── Derived Flags ─────────────────────────────────────────────────────────

  def child_task?
    parent_task_id.present?
  end

  def parent_task
    VolunteerTask.find(parent_task_id) if parent_task_id
  end

  def currently_cooling_down?(date: self.class.business_date)
    status == 'recurring' && next_available.present? && next_available > date
  end

  def weekday_available?(date: self.class.business_date)
    child_task? || !MULTI_USE_STATUSES.include?(status) || day_of_week.nil? || self.class.matching_weekdays(date).include?(day_of_week)
  end

  # ── Instance Methods ──────────────────────────────────────────────────────

  def display_number
    "##{task_number}"
  end

  def shop
    Shop.find(shop_id) if shop_id
  end

  def prerequisite_tools
    ids = Array(prerequisite_tool_ids).map(&:to_s).uniq
    ids.present? ? Tool.where(:id.in => ids) : Tool.none
  end

  def affected_tool_ids=(ids)
    write_attribute(:affected_tool_ids, Array(ids).map { |id| id.to_s.strip.downcase }.reject(&:empty?).uniq)
  end

  # Affected tools describe the work. Never use these references for checkout
  # requirements, and disregard tools hidden, moved or removed after assignment.
  def affected_tools
    return Tool.none if shop_id.blank? || affected_tool_ids.blank?

    Tool.where(shop_id: shop_id, :disabled.ne => true, :id.in => affected_tool_ids)
  end

  def missing_prerequisite_tools(member)
    Tool.where(:id.in => missing_prerequisite_tool_ids(member)).to_a
  end

  def missing_prerequisite_tool_ids(member)
    required_ids = Array(prerequisite_tool_ids).map(&:to_s).uniq
    return [] if required_ids.empty?

    checked_out_ids = ToolCheckout.valid_at.where(
      member_id: member.id,
      revoked_at: nil,
      :tool_id.in => required_ids
    ).pluck(:tool_id).map(&:to_s)
    required_ids - checked_out_ids
  end

  def missing_prerequisite_tool_names(member)
    tools_by_id = VolunteerTaskVisibility.new(self, member).prerequisite_tools.index_by { |tool| tool.id.to_s }
    missing_prerequisite_tool_ids(member).map do |tool_id|
      tools_by_id[tool_id]&.name || "Unavailable tool"
    end
  end

  def eligible_for?(member)
    return false unless member&.status == "activeMember"
    return true if %w[admin board_member resource_manager].include?(member.role)

    missing_prerequisite_tool_ids(member).empty?
  end

  def created_by
    Member.find(created_by_id) if created_by_id
  end

  def claimed_by
    Member.find(claimed_by_id) if claimed_by_id
  end

  def verified_by
    Member.find(verified_by_id) if verified_by_id
  end

  def reusable_claimed_by?(member)
    status == 'reusable' && VolunteerTask.where(
      parent_task_id: id, claimed_by_id: member.id, :status.in => %w[claimed pending completed]
    ).exists?
  end

  # Claim a task.
  # Standard tasks: must be status='available'.
  # Reusable:   creates a child task; member may not have an existing child for this parent.
  # Repeatable: creates a child task; same member may claim multiple times.
  # Recurring:  creates a child task; respects next_available cooldown; sets parent claimed_at + status + next_available.
  def claim!(member, sync_canvas: true)
    reload
    raise Error::Forbidden.new unless member.status == "activeMember"
    claim_time = Time.current
    claim_date = self.class.business_date(time: claim_time)
    raise Error::Forbidden.new unless weekday_available?(date: claim_date)
    raise Error::Forbidden.new unless eligible_for?(member)

    result = case status
    when 'available'
      previous_notification = approval_notification.deep_dup
      update!(status: 'claimed', claimed_by_id: member.id, claimed_at: Time.now)
      Service::VolunteerApprovalReminder.reset!(self, previous_notification: previous_notification)
      self

    when 'reusable'
      raise Error::AlreadyClaimed.new if reusable_claimed_by?(member)

      create_child_task!(member)

    when 'repeatable'
      create_child_task!(member)

    when 'recurring'
      raise Error::CoolingDown.new if currently_cooling_down?(date: claim_date)

      child = create_child_task!(member)
      # Update the parent's cooldown fields
      update!(
        claimed_at:     claim_time,
        status:         'recurring',    # stays recurring; next_available drives visibility
        next_available: claim_date + (days || 1)
      )
      child

    else
      raise Error::Forbidden.new
    end

    enqueue_volunteer_canvas_sync(struck_task_id: child_task? ? parent_task_id : id) if sync_canvas
    result
  end

  def mark_pending!(member)
    reload
    raise Error::Forbidden.new unless status == 'claimed' && claimed_by_id == member.id
    previous_notification = approval_notification.deep_dup
    update!(status: 'pending', completed_at: Time.now)
    Service::VolunteerApprovalReminder.reset!(self, previous_notification: previous_notification)
    VolunteerApproverNotification.notify!(self)
  end

  def complete!(verifier)
    reload
    raise Error::Forbidden.new if verifier.id == claimed_by_id
    raise Error::Forbidden.new unless status == 'pending'

    notification = Service::VolunteerApprovalReminder.outcome_attributes(
      self, outcome: "Approved by #{verifier.fullname}"
    ).fetch(:approval_notification, {})
    provisional_notification = notification.empty? ? {} : notification.merge(
      'outcome' => "Credit award not confirmed during approval by #{verifier.fullname}; " \
        'verify whether a credit was saved and correct the award manually'
    )
    Service::VolunteerApprovalReminder.transition_with_outcome!(
      self, { status: 'completed', verified_by_id: verifier.id }, notification: provisional_notification
    )

    approval_error = nil
    credit_created = false
    begin
      credit = VolunteerCredit.create!(
        member_id:    claimed_by_id,
        issued_by_id: verifier.id,
        task_id:      id,
        description:  "Completed bounty task: #{effective_title}",
        credit_value: credit_value,
        status:       'approved'
      )
      credit_created = true
      credit.send(:notify_member_credit_awarded)
      credit.send(:check_discount_threshold!)

      notify_task_verified(verifier)
    rescue => error
      approval_error = error
      raise
    ensure
      begin
        if !credit_created && notification.present?
          notification['outcome'] = "Credit award failed during approval by #{verifier.fullname}; " \
            'verify whether a credit was saved and correct the award manually'
        end
        Service::VolunteerApprovalReminder.record_outcome!(self, notification, expected_status: 'completed')
        Service::VolunteerApprovalReminder.sync_closed!(self)
      rescue
        # The service reports metadata failures. Preserve a simultaneous award
        # failure rather than replacing the existing domain error.
        raise unless approval_error
      end
    end
  end

  def releasable?
    status == 'claimed' || (status == 'completed' && !child_task? && verified_by_id.present?)
  end

  # Release a one-time task for another claim, or deny an active child claim.
  def release!(admin, reason, notify: true, self_release: false, pending_review: false)
    reload
    raise Error::Forbidden.new unless releasable? || (pending_review && status == 'pending')
    raise Error::Forbidden.new if admin.id == claimed_by_id && !(self_release && status == 'claimed')

    former_claimant_id = claimed_by_id

    attributes = { status: child_task? ? 'denied' : 'available', rejection_reason: reason }
    attributes.merge!(claimed_by_id: nil, claimed_at: nil, completed_at: nil, verified_by_id: nil) unless child_task?
    notification = status == 'pending' ? Service::VolunteerApprovalReminder.outcome_attributes(
      self, outcome: "Released by #{admin.fullname}"
    ).fetch(:approval_notification, {}) : {}
    parent = parent_task if child_task?
    if parent&.status == 'recurring'
      VolunteerFeedCache.with_session(VolunteerTask) do |session|
        session.with_transaction do
          reload
          latest = VolunteerTask.where(parent_task_id: parent.id).order_by(claimed_at: :desc, id: :desc).only(:id).first
          Service::VolunteerApprovalReminder.transition_with_outcome!(self, attributes, notification: notification)
          parent.set(next_available: nil, claimed_at: nil) if latest&.id == id
        end
      end
    else
      Service::VolunteerApprovalReminder.transition_with_outcome!(self, attributes, notification: notification)
    end

    if notify
      Service::VolunteerApprovalReminder.sync_closed!(self) if notification.present?
      notify_member_task_released(former_claimant_id, reason) unless self_release
      enqueue_volunteer_canvas_sync
    end
  end

  # Reject a pending task (or deny a child task).
  def reject_pending!(admin, reason, notify: true)
    reload
    raise Error::Forbidden.new unless status == 'pending'
    if admin.id == claimed_by_id && !VolunteerAdministrationAuthorization.allowed?(admin, shop_id)
      raise Error::Forbidden.new
    end

    former_claimant_id = claimed_by_id
    notification = Service::VolunteerApprovalReminder.outcome_attributes(
      self, outcome: "Denied by #{admin.fullname}. Reason: #{reason}"
    ).fetch(:approval_notification, {})

    if child_task?
      Service::VolunteerApprovalReminder.transition_with_outcome!(
        self, { status: 'denied', rejection_reason: reason }, notification: notification
      )
    else
      Service::VolunteerApprovalReminder.transition_with_outcome!(self, {
        status:           'available',
        claimed_by_id:    nil,
        claimed_at:       nil,
        completed_at:     nil,
        rejection_reason: reason
      }, notification: notification)
    end

    if notify
      notify_member_task_rejected(former_claimant_id, reason)
      enqueue_volunteer_canvas_sync
      Service::VolunteerApprovalReminder.sync_closed!(self)
    end
  end

  def cancel!
    reload
    notification = pending_review_outcome_for_status('cancelled')
    Service::VolunteerApprovalReminder.transition_with_outcome!(
      self, { status: 'cancelled' }, notification: notification
    )
    close_pending_review_notification!(notification)
  end

  def update_with_review_outcome!(attributes, actor: nil)
    notification = pending_review_outcome_for_status(attributes[:status] || attributes['status'], actor: actor)
    Service::VolunteerApprovalReminder.transition_with_outcome!(self, attributes, notification: notification)
    notification
  end

  # Generic status edits do not issue credits or run the verification flow.
  # Close an outstanding reminder with that actual outcome, including receipts
  # whose pending-message delivery was already marked finalized.
  def pending_review_outcome_for_status(new_status, actor: nil)
    return {} if new_status.blank? || new_status == status

    receipt = approval_notification.to_h
    open_receipt = receipt['closed_at'].blank? && (receipt['started_at'].present? || receipt['ts'].present?)
    return {} unless status == 'pending' || open_receipt

    actor_description = actor ? " by #{actor.fullname}" : ''
    outcome = case new_status
    when 'cancelled'
      "Task cancelled#{actor_description}"
    when 'completed'
      "Task marked completed#{actor_description} through a status edit; no credits were issued by this edit"
    when 'denied'
      "Denied#{actor_description} through a task status edit"
    else
      "Pending review ended#{actor_description}; task status changed to #{new_status}"
    end
    Service::VolunteerApprovalReminder.outcome_attributes(self, outcome: outcome).fetch(:approval_notification, {})
  end

  def close_pending_review_notification!(notification)
    return if notification.empty?

    Service::VolunteerApprovalReminder.sync_closed!(self)
  end

  private

  def round_credit_value
    self.credit_value = credit_value.ceil(1) if credit_value&.finite?
  end

  def retire_reminders_before_destruction(&destroy)
    Service::VolunteerApprovalReminder.prepare_task_destruction!(self)
    VolunteerClaimReminder.with_task_destruction(self, &destroy)
  end

  # Build and save a child task document for multi-use claim patterns.
  def create_child_task!(member)
    child = VolunteerTask.new(
      title:         title,
      description:   description,
      credit_value:  credit_value,
      shop_id:       shop_id,
      prerequisite_tool_ids: Array(prerequisite_tool_ids),
      affected_tool_ids: affected_tools.pluck(:id),
      created_by_id: created_by_id,
      parent_task_id: id,
      status:        'claimed',
      claimed_by_id: member.id,
      claimed_at:    Time.now
    )
    child.save!
    child
  end

  # Use the parent task's title when displaying a child task for notifications.
  def effective_title
    child_task? ? (parent_task&.title || title) : title
  end

  def assign_task_number
    counter_key = 'volunteer_task_counter'
    current     = SystemConfig.get(counter_key).to_i
    next_number = current + 1
    SystemConfig.set(counter_key, next_number.to_s)
    self.task_number = next_number
  end

  def credit_value_within_max
    max = ticket_id ? VolunteerTask.ticket_bounty_max_credit : VolunteerTask.max_credit_value
    if credit_value && credit_value > max
      errors.add(:credit_value, "cannot exceed #{max} credits (current maximum). Contact an admin to increase the limit.")
    end
  end

  def days_required_for_recurring
    if status == 'recurring' && days.blank?
      errors.add(:days, 'must be set for recurring tasks')
    end
  end

  def prerequisites_belong_to_shop
    ids = Array(prerequisite_tool_ids).map(&:to_s).reject(&:blank?).uniq
    return if ids.empty?

    if shop_id.blank?
      errors.add(:prerequisite_tool_ids, 'require an associated shop')
      return
    end

    valid_ids = Tool.where(shop_id: shop_id, :id.in => ids).pluck(:id).map(&:to_s)
    errors.add(:prerequisite_tool_ids, 'must belong to the associated shop') unless (ids - valid_ids).empty?
  end

  def affected_tools_belong_to_shop
    return if affected_tool_ids.blank?

    if shop_id.blank?
      errors.add(:affected_tool_ids, 'require an associated shop')
    elsif affected_tools.count != affected_tool_ids.size
      errors.add(:affected_tool_ids, 'must be non-hidden tools in the associated shop')
    end
  end

  def enqueue_volunteer_canvas_sync(struck_task_id: nil)
    effective_shop_id = shop_id || parent_task&.shop_id
    return if effective_shop_id.blank?

    VolunteerSlackCanvasSyncJob.perform_later(
      effective_shop_id.to_s,
      struck_task_id&.to_s
    )
  rescue => error
    Rails.logger.error(
      "[VolunteerSlackCanvasEnqueueError] task_id=#{id} error=#{error.class}: #{error.message}"
    )
    Honeybadger.notify(error) if defined?(Honeybadger)
  end

  def notify_task_verified(verifier)
    claimant      = Member.find(claimed_by_id) rescue nil
    claimant_name = claimant&.fullname || 'Unknown member'

    ::Service::SlackConnector.send_slack_message(
      "✅ *#{verifier.fullname}* verified task *#{effective_title}* (#{display_number}) " \
      "complete for *#{claimant_name}*. Credit issued!",
      VolunteerCredit.pending_slack_channel
    )
  rescue => e
    Service::ErrorReporter.notify(e)
  end

  def notify_member_task_released(member_id, reason)
    slack_user = SlackUser.find_by(member_id: member_id)
    return unless slack_user

    ::Service::SlackConnector.send_slack_message(
      "ℹ️ Your claim on *#{effective_title}* (#{display_number}) has been released. " \
      "Reason: #{reason}.",
      slack_user.slack_id
    )
  rescue => e
    Service::ErrorReporter.notify(e)
  end

  def notify_member_task_rejected(member_id, reason)
    slack_user = SlackUser.find_by(member_id: member_id)
    return unless slack_user

    ::Service::SlackConnector.send_slack_message(
      "ℹ️ Your completion of *#{effective_title}* (#{display_number}) was not verified. " \
      "Reason: #{reason}. The task is now available for reclaiming.",
      slack_user.slack_id
    )
  rescue => e
    Service::ErrorReporter.notify(e)
  end
end
