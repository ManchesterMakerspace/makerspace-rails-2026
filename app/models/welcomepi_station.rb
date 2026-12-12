class WelcomepiStation
  include Mongoid::Document
  store_in collection: 'welcomepi_stations'

  field :name, type: String
  field :token_digest, type: String
  field :grants, type: Array, default: []
  field :revision, type: Integer, default: 1
  field :created_at, type: Time
  field :modified_at, type: Time
  field :attendance_guard, type: Integer, default: 0
  index({ token_digest: 1 }, unique: true)
  index({ name: 1 }, unique: true, collation: { locale: 'en', strength: 2 })
  validates :name, presence: true
  validates :token_digest, format: { with: /\A[0-9a-f]{64}\z/ }

  def self.valid_token?(token)
    token.is_a?(String) && /\A[0-9a-fA-F]{64}\z/.match?(token)
  end

  def self.authenticate(token)
    return unless valid_token?(token)
    where(token_digest: Digest::SHA256.hexdigest(token)).only(:id, :revision).first
  end

  def self.from_authorization(header)
    authenticate(header.to_s[/\ABearer ([^\s]+)\z/, 1])
  end

  def public_attributes
    { id: id.to_s, name: name, revision: revision, grants: grants, created_at: created_at, modified_at: modified_at }
  end

  # Never cache the authorization decision. The caller has already verified this
  # exact revision by digest. Old cache entries become unreachable on rotation.
  def configuration
    key = ['welcomepi-station', self.class.collection.database.name, id.to_s, revision]
    load_current = -> { self.class.where(id: id, revision: revision).first&.public_attributes }
    Rails.cache.fetch(key, skip_nil: true) { load_current.call }
  rescue Redis::BaseError, IOError, SystemCallError
    load_current.call
  end

  def self.effective_scope(grants)
    return { 'shops' => [], 'tools' => {} } if grants.empty?
    enabled = Shop.where(:id.in => grants.pluck('shop_id'), :disabled.ne => true).pluck(:id).map(&:to_s)
    visible = grants.select { |g| enabled.include?(g['shop_id']) }
    whole = visible.select { |g| g['whole_shop'] }.pluck('shop_id')
    tool_ids = visible.flat_map { |g| g['tool_ids'] }
    return { 'shops' => whole, 'tools' => {} } if tool_ids.empty?
    parent_by_tool = Tool.where(:id.in => tool_ids, :disabled.ne => true)
      .pluck(:id, :shop_id).to_h.transform_keys(&:to_s).transform_values(&:to_s)
    tools = visible.flat_map do |g|
      g['tool_ids'].select { |id| parent_by_tool[id] == g['shop_id'] }
    end
    { 'shops' => whole, 'tools' => tools.to_h { |id| [id, parent_by_tool.fetch(id)] } }
  end

  def self.matches?(reservation, scope)
    shop = reservation.shop_id.to_s
    return true if scope.fetch('shops').include?(shop)
    tools = scope.fetch('tools')
    return tools.value?(shop) if reservation.reservation_scope == 'shop'
    reservation.tool_ids.any? { |id| tools[id.to_s] == shop }
  end
end
