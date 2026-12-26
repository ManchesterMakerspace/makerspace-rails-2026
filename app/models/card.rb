class Card
  include Mongoid::Document
  field :uid #Member's CardID as string
  field :holder, type: String #Member's name
  field :expiry, type: Integer #Member's expirationTime
  field :validity, type: String #Member's Status
  attr_accessor :card_location, :skip_provisioning_enqueue
  attr_accessor :defer_assignment_effects

  before_create :set_expiration, :set_holder
  before_update :set_expiration
  after_create :complete_assignment!, unless: :defer_assignment_effects
  after_update :enqueue_member_provisioning

  validates :uid, presence: true, uniqueness: true

  index({ uid: 1 }, {
    unique: true,
    partial_filter_expression: { uid: { '$type' => 'string' } }
  })

  belongs_to :member, class_name: 'Member', inverse_of: :access_cards

  @@memberStatuses = {
    active: "activeMember",
    revoked: "revoked",
    nonMember: "nonMember",
    lost: "lost",
    stolen: "stolen",
    suspended: "suspended",
    expired: "expired"
  }

  @@activeStatuses = [
    @@memberStatuses[:active],
    @@memberStatuses[:nonMember],
    @@memberStatuses[:expired],
  ]

  def is_active?
    @@activeStatuses.include?(self.validity)
  end

  def invalidate
    self.card_location = @@memberStatuses[:lost]
    self.save!
  end

  def complete_assignment!
    finalize_assignment!
    perform_assignment_effects!
  end

  # Database state must be finalized before the assignment audit is captured.
  def finalize_assignment!
    activate_pending_member
    update_rejection_card
  end

  # Run only after the assignment transaction commits.
  def perform_assignment_effects!
    begin
      GiftMembership.release_held!(member_id)
    rescue Mongo::Error => error
      Rails.logger.error("[Card] held gift processing failed member_id=#{member_id} error=#{error.class}")
    end
    settle_open_member_invoices
    enqueue_member_provisioning
    HouseholdSetupReminder.notify(member, trigger: :fob)
  end

  private
  def activate_pending_member
    return unless member&.status == 'pending'

    member.set(status: 'activeMember')
    set(validity: 'activeMember') if validity == 'pending'
  end

  def set_holder
    self.holder = self.member.fullname
  end

  def set_expiration
    self.expiry = self.member.expirationTime
    if (!!self.card_location)
      self.validity = self.card_location
    elsif (self.validity != @@memberStatuses[:lost] && self.validity != @@memberStatuses[:stolen])
      self.validity = self.member.status
    end
  end

  def update_rejection_card
    rejection_card = RejectionCard.find_by(uid: self.uid)
    rejection_card.update_attributes!(holder: self.member.fullname) unless rejection_card.nil?
  end

  def settle_open_member_invoices
    if self == self.member.access_cards.first
      # A refunded payment must not grant membership time when it is finally applied.
      open_invoices = self.member.invoices.without_open_gifts.where(settled_at: nil, :refunded.ne => true,
        membership_paid_reversed_at: nil).any_of(
          { :transaction_id.nin => ["", nil] }, { :membership_paid_confirmed_at.ne => nil }
        )
      # A held payment whose settlement was declined must not grant membership time (see Invoice#reverse_invoice_operation).
      open_invoices = open_invoices.reject { |i| i.last_failed_transaction_id.present? && i.last_failed_transaction_id == i.transaction_id }
      open_invoices.each { |i| i.send(:execute_invoice_operation) }
    end
  end

  def enqueue_member_provisioning
    return if skip_provisioning_enqueue
    MemberProvisioningJob.perform_later(member_id.to_s)
  end
end
