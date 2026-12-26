class GiftCertificate
  include Mongoid::Document
  include Mongoid::Timestamps

  store_in collection: 'giftcertificate'
  field :_id, type: Integer
  belongs_to :purchaser, class_name: 'Member', inverse_of: nil
  belongs_to :invoice, inverse_of: nil
  belongs_to :member, optional: true, inverse_of: nil
  field :months, type: Integer
  field :amount_cents, type: Integer
  field :currency, type: String, default: 'USD'
  field :price_plan_id, type: String
  field :authorized_by, type: String
  field :purchase_request_id, type: String
  field :purchase_fingerprint, type: String
  field :customer_id, type: String
  field :code_digest, type: String
  field :code_suffix_digest, type: String
  field :sale_reference, type: String
  field :sale_suffix, type: String
  field :encrypted_code, type: String
  field :status, type: String, default: 'pending'
  field :transaction_id, type: String
  field :purchased_at, type: Time
  field :settled_at, type: Time
  field :checked_at, type: Time
  field :review_reason, type: String
  field :refund_transaction_id, type: String
  field :refund_requested_at, type: Time
  field :refund_reviewer_id, type: BSON::ObjectId
  field :refund_decided_at, type: Time
  field :refunded_at, type: Time
  field :redeemed_at, type: Time
  field :redeemed_by_id, type: BSON::ObjectId
  field :redemption_request_id, type: String
  field :redemption_channel, type: String
  field :gift_redemption_id, type: String
  field :applied_expiration_at, type: Time
  field :delivery_events, type: Array, default: []

  STATES = %w[pending outstanding refund_requested refunding review redeemed refunded failed].freeze
  UNCLAIMED = %w[outstanding refund_requested refunding review].freeze
  validates :status, inclusion: { in: STATES }
  validates :months, inclusion: { in: [1, 3] }
  validates :amount_cents, numericality: { only_integer: true, greater_than: 0 }
  validates :code_digest, :encrypted_code, :customer_id, :purchase_request_id, :purchase_fingerprint, presence: true

  index({ invoice_id: 1 }, unique: true)
  index({ code_digest: 1 }, unique: true)
  index({ purchaser_id: 1, purchase_request_id: 1 }, unique: true)
  index({ transaction_id: 1 }, unique: true, partial_filter_expression: { transaction_id: { '$type' => 'string' } })
  index({ status: 1, created_at: -1 })
  index({ purchaser_id: 1, created_at: -1 })
  index({ member_id: 1, redeemed_at: -1 })
  index({ code_suffix_digest: 1 })
  index({ sale_reference: 1 })
  index({ sale_suffix: 1 })
  index({ checked_at: 1 })
  index({ delivery_events: 1 })

  # Legacy references can be a full sale ID or just five characters.
  # A collision needs staff investigation, never a second membership.
  def self.portal_reference?(value)
    return true if value.match?(/\A[0-9]{14}\z/)
    return true if value.match?(/\A[1-9][0-9]{3,17}\z/) && where(id: value.to_i).exists?
    return true if where(sale_reference: value.upcase).exists?
    return false unless value.length == 5
    return true if where(sale_suffix: value.upcase).exists?
    return false unless value.match?(/\A[0-9]{5}\z/) && where(:code_suffix_digest.ne => nil).exists?
    where(code_suffix_digest: GiftCertificates::Code.digest("suffix:#{value}")).exists?
  end

  # Check before every new sale. A restored database can be missing
  # secondary indexes even if this process has already issued certificates.
  def self.require_purchase_indexes!
    indexes = collection.indexes.to_a
    required = [%w[code_digest], %w[invoice_id], %w[purchaser_id purchase_request_id], %w[transaction_id]]
    ready = required.all? do |keys|
      indexes.any? do |index|
        next false unless index['unique'] && index['key'].keys == keys && !index['sparse']
        filter = index['partialFilterExpression']
        filter.nil? || (keys == ['transaction_id'] && filter == { 'transaction_id' => { '$type' => 'string' } })
      end
    end
    return if ready

    Rails.logger.error('Gift certificate indexes missing. Run db:gift_certificate_indexes before selling.')
    raise Error::UnprocessableEntity.new('Gift purchases are temporarily unavailable.')
  end

  def self.enabled?
    ENV['GIFT_CERTIFICATES_ENABLED'] == 'true'
  end

  def self.sales?
    enabled? && ENV['GIFT_CERTIFICATE_SALES_PAUSED'] != 'true'
  end

  def self.unclaimed
    where(:status.in => UNCLAIMED, :settled_at.ne => nil)
  end

  def available?
    status == 'outstanding' && settled_at.present? && transaction_id.present? && !review_reason && !redeemed_at
  end

  def amount
    BigDecimal(amount_cents.to_s) / 100
  end

  # Secret fields must never travel through a generic serializer.
  def as_json(*)
    { id: id, months: months, status: status }
  end

  def inspect
    "#<GiftCertificate id=#{id} status=#{status}>"
  end
end
