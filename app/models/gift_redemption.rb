class GiftRedemption
  include Mongoid::Document
  include Mongoid::Timestamps::Created

  # The prefixed, canonical reference is the transaction ID. MongoDB's
  # built-in _id index protects it across all members, including held gifts.
  field :_id, type: String
  field :suffix, type: String
  field :gift_certificate_id, type: Integer
  index({ gift_certificate_id: 1 }, unique: true,
    partial_filter_expression: { gift_certificate_id: { '$type' => 'number' } })
  field :months, type: Integer
  field :amount, type: BigDecimal, default: -> { BigDecimal('0') }
  field :applied_at, type: Time
  field :hold_reason, type: String
  belongs_to :member
  belongs_to :actor, class_name: 'Member', inverse_of: nil

  index({ suffix: 1 })
  index({ member_id: 1, applied_at: 1, created_at: -1 })
  index({ created_at: -1 })

  REASON = 'gift_certificate'.freeze
  TERMS = [1, 3, 6, 12].freeze
  PREFIX = 'GIFT-'.freeze
  validates :months, inclusion: { in: TERMS }
  validates :amount, numericality: { equal_to: 0 }
  validates :id, format: { with: /\AGIFT-(?:[A-Z0-9]{1,64}|GC-[0-9]+)\z/ }

  scope :held, -> { where(applied_at: nil) }

  def self.gift_id?(id)
    id.to_s.upcase.start_with?(PREFIX)
  end

  def self.claim!(reference, member:, actor:, months:)
    suffix = reference.last(5)
    # A unique suffix would reject two distinct full IDs. Serialize the
    # check on one shared document instead, even for different recipients.
    collection.database[:gift_reference_guards].find(_id: suffix).update_one(
      { '$inc' => { revision: 1 } }, MembershipPaidCredit.session_options.merge(upsert: true))
    id = PREFIX + reference
    taken = if reference.length == 5
      where(suffix: suffix).exists?
    else
      where(:_id.in => [id, PREFIX + suffix]).exists?
    end
    raise Error::UnprocessableEntity.new('This gift certificate has already been redeemed.') if taken

    create!(id: id, suffix: suffix, member: member, actor: actor, months: months)
  end
end
