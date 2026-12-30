# Runs under FixTicketDeliveryLease. Persist the allocated Slack ID before
# sending the bytes, so a lost completion response never triggers another upload.
class FixTicketPhotoTransfer
  def initialize(ticket, event)
    @ticket = ticket
    @event = event
  end

  def call(channel: nil, thread_ts: nil)
    return unless @event.photos.any? { |photo| photo['status'] == 'pending' }
    @user = SlackUser.where(member_id: @event.actor_id).first&.slack_id
    destination = channel ? { channel_id: channel, thread_ts: thread_ts } : {}
    @event.photos.each_with_index do |photo, index|
      next unless photo['status'] == 'pending'
      Thread.current[:fix_delivery_lease]&.call
      result = photo['file'] ? reconcile(photo, destination) : transfer(photo, index, destination)
      Thread.current[:fix_delivery_lease]&.call
      result['position'] = photo['position'] if photo['position'] && result['status'] == 'failed'
      persist(index, result)
      FixTicketPhotoUpload.where(actor_id: @event.actor_id, photo_id: photo['id']).delete_all unless photo['source']
    end
    # Include earlier failures if a later file required another delivery attempt.
    failed = @event.photos.each_with_index.filter_map do |photo, index|
      photo['position'] || index + 1 if photo['status'] == 'failed'
    end
    return if failed.empty?
    FixTicketPhotos.notify(@user, "Ticket photo(s) #{failed.join(', ')} could not be saved. Please add them again as a follow-up.")
  end

  private

  def persist(index, photo)
    # Update one element only. Another image may have been invalidated by a
    # concurrent Slack deletion webhook.
    FixTicketEvent.collection.find(_id: @event.id).update_one({ '$set' => { "photos.#{index}" => photo } })
    @event.photos[index] = photo
  end

  def transfer(photo, index, destination)
    id = photo.fetch('id')
    data = if photo['source']
      source = FixTicketPhotos.encryptor.decrypt_and_verify(photo['source'], purpose: "input/#{id}")
      raise ToolPhotoFile::Invalid unless source.present? && @user.present?
      ToolPhotoFile.import(source, @user)
    else
      FixTicketPhotoUpload.where(actor_id: @event.actor_id, photo_id: id, claimed: true).first&.bytes&.data
    end
    raise ToolPhotoFile::Missing if data.blank?

    file_id = ToolPhotoFile.upload(data, filename: 'ticket-photo.jpg', **destination) do |allocated|
      raise ToolPhotoFile::Unavailable if allocated.blank?
      Thread.current[:fix_delivery_lease]&.call
      photo['file'] = protect(id, allocated)
      persist(index, photo)
    end
    ready(id, file_id)
  rescue ToolPhotoFile::Missing, ToolPhotoFile::Invalid, ToolPhotoFile::Unavailable,
      ActiveSupport::MessageEncryptor::InvalidMessage
    photo['file'] ? reconcile(photo, destination) : failed(id)
  end

  def protect(id, file_id)
    FixTicketPhotos.encryptor.encrypt_and_sign(file_id, purpose: "#{@ticket.id}/#{id}")
  end

  def ready(id, file_id)
    { 'id' => id, 'status' => 'ready', 'file' => protect(id, file_id), 'digest' => Digest::SHA256.hexdigest(file_id) }
  end

  def failed(id)
    { 'id' => id, 'status' => 'failed' }
  end

  def reconcile(photo, destination)
    id = photo['id']
    file_id = FixTicketPhotos.encryptor.decrypt_and_verify(photo['file'], purpose: "#{@ticket.id}/#{id}")
    return failed(id) unless file_id
    file = ToolPhotoFile.verify(file_id)
    if destination.any?
      shares = (file['shares'] || {}).values.flat_map { |channels| Array(channels[destination[:channel_id]]) }
      return failed(id) unless shares.any? { |share| share['thread_ts'] == destination[:thread_ts] }
    end
    ready(id, file_id)
  rescue ToolPhotoFile::Unavailable
    # A lost response followed by a temporary lookup error is inconclusive.
    # Retry the lookup only, never the upload, and bound the wait for later events.
    raise if @event.created_at > 10.minutes.ago
    failed(id)
  rescue ToolPhotoFile::Missing, ActiveSupport::MessageEncryptor::InvalidMessage
    failed(id)
  end
end
