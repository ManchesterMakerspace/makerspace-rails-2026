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
      if result['status'] == 'failed'
        result['position'] = photo['position'] || index + 1
        # Audit each definitive failure before advancing to the next photo,
        # even if a later lookup must retry or no private DM can be sent.
        FixTicketPhotoFailure.record!('transfer', result.fetch('reason'),
          ticket_id: @ticket.id, position: result['position'])
      end
      persist(index, result)
      FixTicketPhotoUpload.where(actor_id: @event.actor_id, photo_id: photo['id']).delete_all unless photo['source']
    end
    # Include earlier failures if a later file required another delivery attempt.
    failed = @event.photos.each_with_index.filter_map do |photo, index|
      [photo['position'] || index + 1, photo['reason']] if photo['status'] == 'failed'
    end.to_h
    return if failed.empty?
    FixTicketPhotos.notify(@user, "#{FixTicketPhotos.failure_summary(failed)} Please add failed photos again as a follow-up.")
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
      raise ToolPhotoFile::Invalid, :owner unless source.present? && @user.present?
      ToolPhotoFile.import(source, @user)
    else
      FixTicketPhotoUpload.where(actor_id: @event.actor_id, photo_id: id, claimed: true).first&.bytes&.data
    end
    raise ToolPhotoFile::Missing if data.blank?

    file_id = ToolPhotoFile.upload(data, filename: 'ticket-photo.jpg', **destination) do |allocated|
      raise ToolPhotoFile::Unavailable, :upload if allocated.blank?
      Thread.current[:fix_delivery_lease]&.call
      photo['file'] = protect(id, allocated)
      persist(index, photo)
    end
    ready(id, file_id)
  rescue ToolPhotoFile::Failure, ActiveSupport::MessageEncryptor::InvalidMessage => error
    reason = FixTicketPhotoFailure.reason(error)
    return failed(id, reason) unless photo['file']

    # Keep the original safe explanation if confirmation must run in a later job.
    photo['upload_error'] = reason
    persist(index, photo)
    reconcile(photo, destination)
  end

  def protect(id, file_id)
    FixTicketPhotos.encryptor.encrypt_and_sign(file_id, purpose: "#{@ticket.id}/#{id}")
  end

  def ready(id, file_id)
    { 'id' => id, 'status' => 'ready', 'file' => protect(id, file_id), 'digest' => Digest::SHA256.hexdigest(file_id) }
  end

  def failed(id, reason)
    { 'id' => id, 'status' => 'failed', 'reason' => reason }
  end

  def reconcile(photo, destination)
    id = photo['id']
    file_id = FixTicketPhotos.encryptor.decrypt_and_verify(photo['file'], purpose: "#{@ticket.id}/#{id}")
    return failed(id, 'The saved photo reference could not be read.') unless file_id
    file = ToolPhotoFile.verify(file_id)
    if destination.any?
      shares = (file['shares'] || {}).values.flat_map { |channels| Array(channels[destination[:channel_id]]) }
      unless shares.any? { |share| share['thread_ts'] == destination[:thread_ts] }
        return failed(id, [photo['upload_error'], 'Slack did not share the file in the ticket thread.'].compact.join(' '))
      end
    end
    ready(id, file_id)
  rescue ToolPhotoFile::Unavailable, ToolPhotoFile::Missing, ActiveSupport::MessageEncryptor::InvalidMessage => error
    # A lost response followed by a temporary lookup error is inconclusive.
    # Retry the lookup only, never the upload, and bound the wait for later events.
    raise if error.is_a?(ToolPhotoFile::Unavailable) && @event.created_at > 10.minutes.ago
    failed(id, [photo['upload_error'], FixTicketPhotoFailure.reason(error)].compact.uniq.join(' '))
  end
end
