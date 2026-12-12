class ToolPhotos
  def self.encryptor
    key = Rails.application.key_generator.generate_key('tool-photo-files-v1', 32)
    ActiveSupport::MessageEncryptor.new(key, cipher: 'aes-256-gcm', serializer: JSON)
  end

  def self.deleted(file_id)
    return unless file_id.is_a?(String) && file_id.present?
    digest = Digest::SHA256.hexdigest(file_id)
    Tool.where('photos.digest' => digest).each do |tool|
      tool.photos.select { |p| p['digest'] == digest }.each { |photo| new(tool).remove(photo, invalid: true) }
    end
  end

  def initialize(tool)
    @tool = tool
  end

  def daily_id
    day = Time.current.in_time_zone('America/New_York').strftime('%Y%m%d').to_i
    @tool.photo_ids.sample(random: Random.new(day))
  end

  def daily_url
    id = daily_id
    "/api/tool/#{@tool.id}/public/photo/#{id}" if id
  end

  def find(id)
    @tool.photos.find { |photo| photo['id'] == id }
  end

  def add(encoded, request_id:, actor: nil)
    source = actor ? 'portal' : 'ledger'
    raise ToolPhotoFile::Invalid unless request_id.is_a?(String) && request_id.match?(/\A[a-zA-Z0-9_-]{12,100}\z/)
    receipt = Digest::SHA256.hexdigest([source, actor&.id, request_id].join(':'))
    # Receipt and append commit in one tool update. A retry after removal
    # acknowledges the original import without resurrecting a removed file.
    CheckoutMutationLock.with(member_id: 'tool-photo', tool_id: "#{@tool.id}:#{receipt}") do
      current = Tool.where(id: @tool.id, shop_id: @tool.shop_id).only(:photo_receipts).first
      raise Error::Conflict.new('Tool moved or unavailable') unless current
      return current.photo_receipts[receipt] if current.photo_receipts.key?(receipt)

      bytes = ToolPhotoFile.normalize(encoded)
      file_id = ToolPhotoFile.upload(bytes)
      id = SecureRandom.uuid
      photo = { 'id' => id, 'source' => source, 'added_at' => Time.current,
        'digest' => Digest::SHA256.hexdigest(file_id),
        'file' => self.class.encryptor.encrypt_and_sign(file_id, purpose: @tool.id.to_s) }
      selector = { _id: @tool.id, shop_id: @tool.shop_id, "photo_receipts.#{receipt}" => { '$exists' => false } }
      result = Tool.collection.update_one(selector,
        '$push' => { photos: photo }, '$set' => { "photo_receipts.#{receipt}" => id, last_photo_added_at: photo['added_at'] })
      if result.modified_count.zero?
        saved = Tool.where(id: @tool.id).first&.photo_receipts&.[](receipt)
        return saved if saved
        raise Error::Conflict.new('Tool moved or unavailable')
      end
      audit('tool_photo_added', actor)
      id
    end
  end

  def file_id(photo)
    self.class.encryptor.decrypt_and_verify(photo.fetch('file'), purpose: @tool.id.to_s) || raise(ToolPhotoFile::Unavailable)
  rescue ActiveSupport::MessageEncryptor::InvalidMessage
    raise ToolPhotoFile::Unavailable
  end

  def read(photo, public_image: false)
    key = cache_key(photo)
    bytes = cache { Rails.cache.read(key) } if public_image
    return bytes if bytes
    bytes = ToolPhotoFile.download(file_id(photo))
    cache { Rails.cache.write(key, bytes, expires_in: 7.days) } if public_image
    bytes
  rescue ToolPhotoFile::Missing
    remove(photo, invalid: true)
    raise
  end

  def remove(photo, actor: nil, invalid: false)
    id = photo.fetch('id')
    update = { '$pull' => { photos: { id: id } } }
    update['$addToSet'] = { photo_alerts: id } if invalid
    filter = { _id: @tool.id, 'photos.id' => id }
    filter[:shop_id] = @tool.shop_id if actor
    return false if Tool.collection.update_one(filter, update).modified_count.zero?

    cache { Rails.cache.delete(cache_key(photo)) }
    audit(invalid ? 'tool_photo_invalidated' : 'tool_photo_removed', actor)
    alert(id) if invalid
    true
  end

  def alert(id)
    CheckoutMutationLock.with(member_id: 'photo-alert', tool_id: id) do
      return unless Tool.where(id: @tool.id, photo_alerts: id).exists?
      name = ERB::Util.html_escape(@tool.name)
      shop = ERB::Util.html_escape(@tool.shop&.name)
      result = Service::SlackConnector.send_slack_message(
        "Removed an invalid Slack photo for #{name} in #{shop} (tool #{@tool.id}). The file is missing or deleted.",
        Service::SlackConnector.logs_channel, source: 'ToolPhotos', client_msg_id: id)
      Tool.collection.update_one({ _id: @tool.id }, '$pull' => { photo_alerts: id }) if result && result['ok']
    end
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] alert pending for #{@tool.id}: #{e.class}")
  end

  private

  def cache_key(photo)
    "public-tool-photo/v1/#{@tool.id}/#{photo.fetch('id')}"
  end

  def cache
    yield
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] cache unavailable: #{e.class}")
    nil
  end

  def audit(event, actor)
    Service::AuditLogger.log(log_type: 'portal', event_type: event, actor: actor,
      resource_type: 'Tool', resource_id: @tool.id)
  end
end
