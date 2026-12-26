class Invoice
  include Mongoid::Document
  include Mongoid::Search
  include ActiveModel::Serializers::JSON
  include Service::SlackConnector
  include Publishable

  OPERATION_RESOURCES = {
    "member" => Member,
    "rental" => Rental,
    "household" => Group,
    # One-off shop charges. ShopFee is a no-op stub — settling a fee invoice
    # runs a Braintree sale but does NOT alter membership expiry.
    "fee" => ShopFee,
  }.freeze
  OPERATION_FUNCTIONS = ["renew="].freeze

  ## Transaction Information
  # User friendly name for invoice displayed on receipt
  field :reservation_id, type: String
  index({ reservation_id: 1 }, { sparse: true })
  after_save :sync_reservation_payment, if: -> { previous_changes.key?("settled_at") && reservation_id.present? }

  def sync_reservation_payment
    ReservationInvoiceSyncJob.perform_later(id.to_s)
  end

  field :name, type: String
  # Any details about the invoice. Also shown on receipt
  field :description, type: String
  field :created_at, type: Time, default: -> { Time.now }
  # When payment submitted.
  field :settled_at, type: Time
  field :due_date # Intentionally don't define type. Mongoid is coercing string so TZ not being applied
  field :amount, type: Float
  field :discount_id, type: String
  field :refunded, type: Boolean, default: false
  field :refund_requested, type: Time
  field :dispute_requested, type: Time
  field :dispute_settled, type: Boolean
  field :locked, type: Boolean, default: false # Deprecated. Lock an invoice to prevent braintree notification race condition
  field :locked_at, type: Time
  field :settlement_processed_at, type: Time
  field :membership_paid_applied_at, type: Time
  field :membership_paid_confirmed_at, type: Time
  field :membership_paid_next_invoice_id, type: BSON::ObjectId
  field :membership_paid_reversed_at, type: Time
  field :membership_paid_source_key, type: String
  field :membership_paid_recipient_ids, type: Array, default: []
  field :membership_paid_operation_revision, type: Integer, default: 0
  field :membership_paid_currency, type: String, default: 'USD'
  field :membership_paid_amount, type: BigDecimal
  field :membership_paid_refunds, type: Array, default: []

  ## Admin/Operation Information
  # How many operations to perform (eg, num of months renewed)
  field :quantity, type: Integer, default: 1
  # What does this do to Resource. One of OPERATION_FUNCTIONS
  field :operation, type: String, default: "renew="
  field :subscription_id, type: String
  # Resource (Member, Rental) id to apply operation to
  field :resource_id, type: String
  # Class name of resource, one of OPERATION_RESOURCES
  field :resource_class, type: String
  # ID of billing plan to/is subscribe(d) to.
  field :plan_id, type: String
  # ID of transaction used to settle invoice
  field :transaction_id, type: String
  # ID of the most recent failed settlement attempt against this invoice --
  # distinct from transaction_id so a failed attempt can never satisfy
  # Invoice.claim_for_transaction's nil-or-matching guard and block a later
  # successful attempt from ever claiming/settling the invoice.
  field :last_failed_transaction_id, type: String
  # Why that charge failed (see PaymentFailure): Braintree's soft/hard decline type, and plain wording safe to show the member.
  field :last_failure_type, type: String
  field :last_failure_message, type: String

  index(
    { transaction_id: 1 },
    {
      unique: true,
      partial_filter_expression: { transaction_id: { '$type' => 'string' } }
    }
  )

  search_in :name, member: %i[firstname lastname email]

  # The gift purchase service is the only creator. Do not expose this as
  # an InvoiceOption or a resource that can execute renew=.
  scope :without_open_gifts, -> { where('$nor' => [{ resource_class: 'gift_certificate', settled_at: nil }]) }
  attr_accessor :issuing_gift
  def gift_purchase?
    resource_class == 'gift_certificate'
  end

  def guard_gift_purchase!
    raise Error::UnprocessableEntity.new('Manage this invoice through Gift Certificates.') if gift_purchase?
  end

  validates :resource_class, inclusion: { in: OPERATION_RESOURCES.keys }, allow_nil: false, unless: :gift_purchase?
  validate :gift_origin
  def gift_origin
    errors.add(:resource_class, 'requires a gift purchase') if gift_purchase? && (new_record? || resource_class_changed?) && !issuing_gift
  end
  validates :operation, inclusion: { in: OPERATION_FUNCTIONS }, allow_nil: false
  validates_numericality_of :amount, greater_than: 0
  validates_numericality_of :quantity, greater_than: 0
  validates :resource_id, presence: true
  validates :due_date, presence: true
  validate :one_active_invoice_per_resource, on: :create, if: Proc.new { (resource_class == "member") }
  validate :resource_exists, on: :create, unless: :gift_purchase?

  belongs_to :member

  before_save :set_due_date
  after_create :send_rental_email, if: Proc.new { (resource_class == "rental" && subscription_id.nil?) || plan_id.nil? }
  after_create :send_shop_charge_slack_notification, if: Proc.new { resource_class == "fee" }

  attr_accessor :found_resource, :payment_method_id

  def settled
    !!self.settled_at
  end

  def settled=(value)
    if value
      self.settled_at ||= Time.now
    else
      self.settled_at = nil
    end
  end

  # Currency arithmetic upstream (discounts, quantity math) can leave amount
  # a hair off a clean 2-decimal value (e.g. 10.350000000000001) due to
  # binary float representation. Braintree rejects such values outright
  # ("Amount is an invalid format"), so normalize on write rather than at
  # every call site.
  def amount=(value)
    super(value.nil? ? value : value.to_f.round(2))
  end

  def set_refund_requested
    self.refund_requested ||= Time.now
    self.save!
  end

  def set_disputed
    self.dispute_settled = true
    self.save!
  end

  def set_dispute_requested
    self.dispute_requested ||= Time.now
    self.save!
  end

  def request_refund
    set_refund_requested
    base_url = Rails.configuration.x.app_base_url
    enque_message("#{member.fullname} has requested a refund of #{amount} for #{name || description} from #{settled_at}. <#{base_url}/billing/transactions/#{transaction_id}|Process refund>")
    BillingMailer.refund_requested(member.email, transaction_id, id.as_json).deliver_later
  end

  def past_due
    return false if gift_purchase?
    if (self.settled || self.transaction_id || membership_paid_confirmed_at)
      false
    else
      (self.due_date && self.due_date < Time.now) # Still outstanding, request after due date
    end
  end

  def submit_for_settlement(gateway=nil, payment_method_id=nil, transaction_id=nil)
    guard_gift_purchase!
    reservation = Reservation.where(id: reservation_id).first if reservation_id.present? && payment_method_id
    if reservation
      ReservationService.send(:with_shop_locks, [reservation.shop_id, "member-#{member_id}"], ttl: 120) do
        reload
        submit_for_settlement_without_reservation_lock(gateway, payment_method_id, transaction_id)
      end
    else
      submit_for_settlement_without_reservation_lock(gateway, payment_method_id, transaction_id)
    end
  end

  def submit_for_settlement_without_reservation_lock(gateway=nil, payment_method_id=nil, transaction_id=nil)
    raise Error::UnprocessableEntity.new("Already paid") if settled
    if membership_paid_confirmed_at.present?
      if payment_method_id.nil? && transaction_id.nil? && membership_paid_applied_at.nil? && settled_at.nil?
        return settle_confirmed_offline_membership
      end
      raise Error::UnprocessableEntity.new('Payment already received. Membership time is held until the first fob is issued.')
    end
    raise Error::UnprocessableEntity.new("Cannot dictate transaction id when creating new transaction") if payment_method_id && transaction_id

    if payment_method_id.nil? && transaction_id.nil? && self.transaction_id.blank? && %w[member household].include?(resource_class)
      # A staff-confirmed cash/check receipt may be held for a first fob too.
      # It has no processor transaction ID, so retain a separate receipt marker.
      update!(membership_paid_confirmed_at: membership_paid_confirmed_at || Time.current,
        membership_paid_amount: membership_paid_amount || BigDecimal(amount.to_s))
      return settle_confirmed_offline_membership
    end

    if payment_method_id
      self.payment_method_id = payment_method_id
      transaction = ::BraintreeService::Transaction.submit_invoice_for_settlement(gateway, self)
    end
    if (self.transaction_id.nil?)
      self.update!({ transaction_id: transaction ? transaction.id : transaction_id })
    end
    settle_invoice

    # Build recurring invoice if applicable
    unless self.plan_id.nil?
      build_next_invoice(gateway)
    end

    transaction
  end

  def reverse_settlement()
    reverse_invoice_operation()
  end

  def settle_invoice
    guard_gift_purchase!
    execute_invoice_operation
  end

  def settle_confirmed_offline_membership
    # The receipt is already durable. Application and the next cycle commit
    # together so either can be retried after a failed attempt.
    MembershipPaidCredit.transaction do
      reload
      inc(membership_paid_operation_revision: 1) # serialize Admin retries, including held payments
      settle_invoice
      if plan_id.present? && membership_paid_next_invoice_id.nil?
        next_invoice = build_next_invoice
        update!(membership_paid_next_invoice_id: next_invoice.id)
      end
    end
    nil
  end

  def build_next_invoice(gateway=nil)
    next_invoice = self.clone
    next_invoice.created_at = Time.now
    next_invoice.settled_at = nil
    next_invoice.refunded = false
    next_invoice.refund_requested = nil
    next_invoice.transaction_id = nil
    next_invoice.dispute_settled = false
    next_invoice.dispute_requested = nil
    next_invoice.locked = false
    next_invoice.locked_at = nil
    next_invoice.settlement_processed_at = nil
    next_invoice.membership_paid_applied_at = nil
    next_invoice.membership_paid_confirmed_at = nil
    next_invoice.membership_paid_next_invoice_id = nil
    next_invoice.membership_paid_reversed_at = nil
    next_invoice.membership_paid_source_key = nil
    next_invoice.membership_paid_recipient_ids = []
    next_invoice.membership_paid_operation_revision = 0
    next_invoice.membership_paid_refunds = []
    next_invoice.membership_paid_amount = nil
    # A failure on THIS cycle must not carry over and misattribute a later,
    # unrelated cancellation of the next cycle's invoice as payment-related
    # (see #send_cancellation_notification's auto_cancelled detection).
    next_invoice.last_failed_transaction_id = nil
    next_invoice.last_failure_type = nil
    next_invoice.last_failure_message = nil
    next_invoice.due_date = self.due_date + self.quantity.months

    if next_invoice.subscription_id && gateway
      subscription = ::BraintreeService::Subscription.get_subscription(gateway, next_invoice.subscription_id)
      next_invoice.amount = subscription.next_billing_period_amount
    end

    next_invoice.save!
    next_invoice
  end

  # Runs for every subscription cancellation, whether a member/admin
  # deliberately canceled it or Braintree auto-canceled it after exhausting
  # its own retry attempts on repeated failed payments. Distinguishing the
  # two matters both for the audit trail (a voluntary cancel already logs
  # its own 'subscription_cancelled' entry at initiation in
  # Billing::SubscriptionsController#destroy -- this entry is the only audit
  # record at all for the auto-canceled case) and for what the member is
  # told, since a stale card is a very different story than "you canceled."
  # last_failed_transaction_id is the reliable signal: it's only set by
  # process_subscription_charge_failure, on this exact invoice/cycle.
  def send_cancellation_notification
    slack_user = SlackUser.find_by(member_id: self.member_id)
    type = self.resource_class == "member" ? "membership" : "rental"
    auto_cancelled = self.last_failed_transaction_id.present?
    reason_clause = auto_cancelled ? " after repeated failed payment attempts" : ""
    message = "#{self.member.fullname}'s #{type} subscription#{type == "rental" ? " for #{self.resource.try(:number) || self.name}" : ""} has been canceled#{reason_clause}."
    begin
      ::Service::SlackConnector.send_slack_message(message, slack_user.slack_id) unless slack_user.nil?
      ::Service::SlackConnector.send_slack_message(message, ::Service::SlackConnector.members_relations_channel)
    rescue => e
      Rails.logger.error("send_cancellation_notification: Slack notify failed: #{e.message}")
    end

    ::Service::AuditLogger.log(
      log_type:        'member',
      event_type:      auto_cancelled ? 'subscription_auto_cancelled_payment_failure' : 'subscription_cancelled',
      resource_type:   'Invoice',
      resource_id:     self.id,
      subject:         self.member,
      after_snapshot:  { subscription_id: self.subscription_id, resource_class: self.resource_class, resource_id: self.resource_id },
      message_details: auto_cancelled ?
        "#{type.capitalize} subscription automatically canceled by Braintree after repeated failed payment attempts (last failed transaction: #{self.last_failed_transaction_id})." :
        "#{type.capitalize} subscription canceled."
    )

    BillingMailer.canceled_subscription(self.member.email, self.resource_class, cancellation_reason: reason_clause).deliver_later

    # A membership subscription ending does not touch the member's rentals, which bill on their
    # own subscriptions. Tell staff and the member so they cancel the rental if they do not
    # want to keep it (#276).
    RentalLapseNotifier.notify_event(self.member, reason: :cancelled) if self.resource_class == "member"
  end

  def self.process_cancellation(invoice_id, skip_notification=false)
    invoice = Invoice.find(invoice_id)

    unless invoice.nil?
      invoice.guard_gift_purchase!
      # Destroy invoices for this subscription that are still outstanding.
      # Explicitly excludes fee invoices — shop charges survive subscription cancellation.
      unless invoice.resource.nil?
        invoice.resource.remove_subscription()
        invoice.resource.reload
      end
      Invoice.where(subscription_id: invoice.subscription_id, settled_at: nil, transaction_id: nil,
        membership_paid_confirmed_at: nil, :resource_class.nin => %w[fee gift_certificate]).destroy unless invoice.subscription_id.nil?
      !skip_notification && invoice.send_cancellation_notification
    end
  end

  # Orphaned invoices: unsettled, have a subscription_id, but the subscription
  # has already been cancelled (the resource's current subscription_id no longer
  # matches). These can block resubscription and need admin cleanup.
  def self.orphaned
    candidates = where(:settled_at => nil, :transaction_id => nil, membership_paid_confirmed_at: nil, :subscription_id.ne => nil)
    candidates.select do |invoice|
      resource = invoice.resource
      resource.nil? || resource.try(:subscription_id) != invoice.subscription_id
    end
  end

  # Force-cancels an orphaned invoice set — destroys all unsettled invoices
  # sharing this subscription_id and clears the resource's subscription fields.
  # Safe to call when the Braintree subscription is already cancelled.
  # Admin only.
  def self.force_cancel(invoice_id)
    invoice = Invoice.find(invoice_id)
    return if invoice.nil?
    invoice.guard_gift_purchase!

    Invoice.where(
      subscription_id: invoice.subscription_id,
      settled_at: nil,
      transaction_id: nil,
      membership_paid_confirmed_at: nil,
      :resource_class.nin => %w[fee gift_certificate]
    ).destroy

    unless invoice.resource.nil?
      invoice.resource.remove_subscription()
      invoice.resource.reload
    end
  end

  def self.resource(class_name, id)
    resource_class = Invoice::OPERATION_RESOURCES[class_name]
    resource_class.find(id) unless resource_class.nil? || id.nil?
  rescue Mongoid::Errors::DocumentNotFound
    nil
  end
  
  def resource
    self.class.resource(self.resource_class, self.resource_id)
  end

  def resource_name
    options = {
      member: "fullname",
      rental: "number",
      household: "group_display_name"
    }
    option = options[self.resource_class.to_sym]
    self.resource.try(option.to_sym) if option
  end

  def generate_subscription_id
    "#{resource_class}_#{resource_id}_#{id}"
  end

  def self.active_invoice_for_resource(resource_id)
    active = self.find_by(resource_id: resource_id, settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil)
  end

  # Not scoped by resource_class: this method has no current call sites in
  # app/ (only referenced from specs), so there's no caller context to scope
  # by. Scope it if a production caller is ever added.
  def self.oldest_active_invoice_matching_amount(resource_id, amount)
    target_amount = BigDecimal(amount.to_s)

    where(resource_id: resource_id, settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil)
      .asc(:created_at)
      .detect { |invoice| BigDecimal(invoice.amount.to_s) == target_amount }
  rescue ArgumentError
    nil
  end

  def self.oldest_active_invoice_for_member_matching_amount(member_id, amount)
    target_amount = BigDecimal(amount.to_s)

    where(member_id: member_id, settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil, :resource_class.ne => 'gift_certificate')
      .asc(:created_at)
      .detect { |invoice| BigDecimal(invoice.amount.to_s) == target_amount }
  rescue ArgumentError
    nil
  end

  def self.oldest_active_subscription_invoice_matching_amount(subscription_id:, plan_id:, resource_id:, member_id:, resource_class:, amount:)
    scopes = []
    scopes << where(subscription_id: subscription_id, resource_class: resource_class, settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil) if subscription_id.present?
    if plan_id.present? && member_id.present? && resource_id.present?
      scopes << where(
        plan_id: plan_id,
        member_id: member_id,
        resource_id: resource_id,
        resource_class: resource_class,
        settled_at: nil,
        transaction_id: nil,
        membership_paid_confirmed_at: nil
      )
    end
    scopes << where(resource_id: resource_id, resource_class: resource_class, settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil) if resource_id.present?

    target_amount = BigDecimal(amount.to_s)
    scopes.each do |scope|
      invoice = scope.asc(:created_at).detect { |candidate| BigDecimal(candidate.amount.to_s) == target_amount }
      return invoice if invoice
    end

    nil
  rescue ArgumentError
    nil
  end

  def self.claim_for_transaction(invoice_id, transaction_id)
    stale_before = 15.minutes.ago
    claimed = collection.find_one_and_update(
      {
        _id: invoice_id,
        resource_class: { '$ne' => 'gift_certificate' },
        settled_at: nil,
        membership_paid_confirmed_at: nil,
        :$and => [
          { :$or => [{ transaction_id: nil }, { transaction_id: transaction_id }] },
          {
            :$or => [
              { locked: { :$ne => true } },
              { locked_at: nil },
              { locked_at: { :$lt => stale_before } }
            ]
          }
        ]
      },
      { :$set => { transaction_id: transaction_id, locked: true, locked_at: Time.current } },
      return_document: :after
    )

    find(claimed["_id"]) if claimed
  rescue Mongo::Error::OperationFailure => error
    raise unless error.code == 11000

    nil
  end

  def self.claim_for_settlement_decline(invoice_id, transaction_id)
    stale_before = 15.minutes.ago
    claimed = collection.find_one_and_update(
      {
        _id: invoice_id,
        transaction_id: transaction_id,
        :$or => [
          { locked: { :$ne => true } },
          { locked_at: nil },
          { locked_at: { :$lt => stale_before } }
        ]
      },
      { :$set => { locked: true, locked_at: Time.current } },
      return_document: :after
    )

    find(claimed["_id"]) if claimed
  end

  def self.search(searchTerms, criteria = Mongoid::Criteria.new(Invoice))
    criteria.full_text_search(searchTerms)
  end

  private
  def set_due_date
    self.due_date = Time.parse(self.due_date).in_time_zone('Eastern Time (US & Canada)') if self.due_date.kind_of?(String)
  end

  def send_rental_email
    # Only send new_invoice email for rental and fee invoices (not recurring membership)
    return unless resource_class == "rental" || resource_class == "fee"
    BillingMailer.new_invoice(self.member.email, self.id.as_json).deliver_later
  end

  def send_shop_charge_slack_notification
    return if reservation_id.present?
    slack_user = SlackUser.find_by(member_id: member_id)
    return if slack_user.nil? || member&.direct_notifications_suppressed?

    portal_url = Rails.configuration.x.app_base_url
    details = description.present? ? "\n#{description}" : ""
    message = "A shop charge has been added to your member portal account: *#{name}* for *$#{format('%.2f', amount)}*.#{details}\n<#{portal_url}|Open the member portal>"
    ::Service::SlackConnector.send_slack_message(message, slack_user.slack_id)
  rescue => e
    Rails.logger.warn("send_shop_charge_slack_notification failed: #{e.message}")
  end

  def execute_invoice_operation
    raise ::Error::NotFound.new if resource.nil?
    unless OPERATION_FUNCTIONS.include?(operation)
      raise ::Error::UnprocessableEntity.new("Unable to process invoice. Invalid operation for invoice #{id}")
    end
    if %w[member household].include?(resource_class)
      applied = MembershipPaidCredit.apply_invoice!(id)
      reload
      enque_message("Delaying processing of invoice #{id}... Is member missing a key?") if applied == :held
      return applied == true
    end
    raise ::Error::NotFound.new if resource.nil?
    operation = OPERATION_FUNCTIONS.find{ |f| f == self.operation }
    raise ::Error::UnprocessableEntity.new("Unable to process invoice. Invalid operation for invoice #{self.id}") if operation.nil?

    # A processed membership payment (applied now, or held until the first fob) brings an
    # inactive or non-member account back to active. Done before the renewal so any
    # existing fob picks up the new status when the expiration is saved.
    resource.reactivate_for_payment! if resource_class == "member" && resource.respond_to?(:reactivate_for_payment!)

    # Test a validation function if it exists
    if !OPERATION_RESOURCES[self.resource_class].method_defined?(:delay_invoice_operation) || (!self.resource.nil? && !self.resource.delay_invoice_operation(operation))
      raise ::Error::UnprocessableEntity.new("Unable to process invoice. Operation failed for invoice #{self.id}") unless resource.execute_operation(operation, self)
      # Skip renewal slack message for fee invoices — no membership change occurred
      resource.send_renewal_slack_message() unless resource_class == "fee"
      self.settled = true
      self.save!
    else
      enque_message("Delaying processing of invoice #{self.id}... Is member missing a key?")
    end
  end

  def reverse_invoice_operation
    if %w[member household].include?(resource_class)
      result = MembershipPaidCredit.reverse_invoice!(id)
      reload
      return result
    end
    reverse_invoice_operation_without_paid_credit
  end

  def reverse_invoice_operation_without_paid_credit
    raise ::Error::NotFound.new if resource.nil?
    operation = OPERATION_FUNCTIONS.find{ |f| f == self.operation }
    raise ::Error::UnprocessableEntity.new("Unable to reverse invoice. Invalid operation for invoice #{self.id}") if operation.nil?

    if settled_at.present?
      raise ::Error::UnprocessableEntity.new("Unable to reverse invoice. Operation failed for invoice #{self.id}") unless resource.reverse_operation(operation, self)
      resource.send_renewal_reversal_slack_message() unless resource_class == "fee"
    elsif transaction_id.present?
      # A payment held until the member's first fob was never applied, so there is nothing to take back, and subtracting
      # months from a membership that never had them would set an expiry in the past. Record the decline so the first fob does
      # not apply a declined payment later (Card#settle_open_member_invoices skips it).
      update!(last_failed_transaction_id: transaction_id)
    end
    self.settled = false
    self.save!
  end

  # Prevent duplicate active member invoices without mutating existing
  # billing records. Scoped to resource_class: "member" — fee invoices
  # (resource_class: "fee") store resource_id == member_id too (see
  # ShopFee), so an unscoped query here would treat an unrelated unpaid
  # shop fee as a "duplicate membership" and block legitimate membership
  # invoice creation. The :resource_class.nin => %w[fee gift_certificate] pattern already used
  # elsewhere in this file (see active_invoice_for_resource below) is the
  # established precedent for this exact scoping concern.
  def one_active_invoice_per_resource
    active = Invoice.where(resource_id: resource_id, resource_class: "member", settled_at: nil, transaction_id: nil, membership_paid_confirmed_at: nil)
    outstanding_invoice = active.first

    return unless outstanding_invoice

    errors.add(
      :base,
      "Please pay outstanding #{outstanding_invoice.description} invoice for " \
        "$#{format('%.2f', outstanding_invoice.amount)} dated " \
        "#{outstanding_invoice.created_at.strftime('%m/%d/%Y')}"
    )
  end

  def resource_exists
    errors.add(:resource, "Invalid resource") unless !!resource
  end
end
