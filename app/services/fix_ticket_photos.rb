# Inputs from the authenticated portal are one-use selection IDs. Slack file
# IDs are accepted only from a verified interaction or a signed message event.
class FixTicketPhotos
  LIMIT = 3
  FILE_ID = /\AF[A-Z0-9]+\z/
  PHOTO_ID = /\A[0-9a-f-]{36}\z/
  LINK = %r{\Ahttps://[A-Za-z0-9-]+\.slack\.com/files/[^\s]+\z}

  class << self
    def encryptor
      key = Rails.application.key_generator.generate_key('ticket-photo-files-v1', 32)
      ActiveSupport::MessageEncryptor.new(key, cipher: 'aes-256-gcm', serializer: JSON)
    end

    def digest(actor, key, slack_source)
      value = slack_source.presence || key
      return if value.blank?
      unless value.is_a?(String) && value.bytesize <= 512
        raise Error::UnprocessableEntity.new('Invalid photo submission key')
      end
      Digest::SHA256.hexdigest([actor.id, slack_source.present? ? 'slack' : 'portal', value].join('/'))
    end

    def validate!(ids, files)
      unless ids.is_a?(Array) && files.is_a?(Array) && (ids + files).size <= LIMIT &&
          (ids + files).uniq.size == (ids + files).size &&
          ids.all? { |id| id.is_a?(String) && PHOTO_ID.match?(id) } &&
          files.all? { |id| id.is_a?(String) && FILE_ID.match?(id) }
        reason = 'Choose up to three different photos.'
        FixTicketPhotoFailure.record!('selection', reason)
        raise Error::UnprocessableEntity.new(reason)
      end
      ids.any? || files.any?
    end

    def prepare!(actor, ids, files)
      validate!(ids, files)
      portal = ids.map do |id|
        FixTicketPhotoUpload.claim!(actor, id)
        { 'id' => id, 'status' => 'pending' }
      end
      portal + files.map do |file_id|
        id = SecureRandom.uuid
        { 'id' => id, 'status' => 'pending', 'source' => encryptor.encrypt_and_sign(file_id, purpose: "input/#{id}") }
      end
    end

    def links!(links)
      unless links.is_a?(Array) && links.size <= 10 && links.all? { |link|
        link.is_a?(Hash) && LINK.match?(link['url'].to_s) && link['url'].size <= 2048 &&
          link['label'].is_a?(String) && link['label'].size.between?(1, 75)
      }
        raise Error::UnprocessableEntity.new('Invalid Slack file links.')
      end
      links.map { |link| link.slice('label', 'url') }
    end

    # This is an independent contribution, never a way to invoke a general
    # ticket mutation or return private ticket details to a channel member.
    def import_reply!(team:, message:)
      root, ts, channel, user = message.values_at('thread_ts', 'ts', 'channel', 'user')
      return if [team, root, ts, channel, user].any?(&:blank?) || ts == root || message['bot_id'].present?
      return unless FixSlack.workspace?(team)
      match = { slack_ticket_team_id: team, slack_ticket_channel_id: channel, slack_ticket_ts: root }
      matches = FixTicket.where(match).limit(2).to_a
      return unless matches.one?
      ticket = matches.first
      member = SlackUser.where(slack_id: user).first&.member
      return unless member&.fully_active_unexpired?
      source = Digest::SHA256.hexdigest([team, channel, ts].join('/'))
      return if FixTicketEvent.where(ticket_id: ticket.id, submission_digest: source).exists?
      # Do not hold the reporter transaction across Slack requests or decoding.
      staged = {}
      skipped = {}
      seen = Set.new
      Array(message['files']).each_with_index do |file, index|
        next unless file.is_a?(Hash) && file['user'].in?([nil, user]) && FILE_ID.match?(file['id'].to_s)
        next unless seen.add?(file['id'])
        # Some signed events contain only a file ID. The authenticated import
        # fetches files.info and verifies type and ownership before downloading.
        type = file['mimetype'].to_s
        next if type.present? && !type.start_with?('image/') && type != 'application/octet-stream'
        if type.start_with?('image/') && !%w[image/jpeg image/png].include?(type)
          skipped[index + 1] = 'Choose a still JPEG or PNG.'
          next
        end
        key = Digest::SHA256.hexdigest("#{source}/#{file['id']}")
        if staged.length >= LIMIT
          skipped[index + 1] = 'Only three photos can be imported per reply.'
        else
          bytes = ToolPhotoFile.import(file['id'], user)
          staged[FixTicketPhotoUpload.store!(member, key, bytes)] = index + 1
        end
      rescue ToolPhotoFile::Failure => error
        skipped[index + 1] = FixTicketPhotoFailure.reason(error)
      end
      if skipped.any?
        skipped.each do |position, reason|
          FixTicketPhotoFailure.record!('Slack reply', reason, ticket_id: ticket.id, position: position)
        end
        notify(user, "Attachments #{skipped.keys.join(', ')} were not imported. #{failure_summary(skipped)} Resubmit up to three valid photos per reply.")
      end
      return if staged.empty?
      imported = false
      FixTicketService.transaction(ticket.reporter_id) do
        imported = false
        next unless SlackUser.where(slack_id: user, member_id: member.id).exists? && member.reload.fully_active_unexpired?
        ticket = FixTicket.where(match.merge(id: ticket.id)).first
        next unless ticket && !FixTicketEvent.where(ticket_id: ticket.id, submission_digest: source).exists?
        photos = prepare!(member, staged.keys, [])
        photos.each { |photo| photo['position'] = staged.fetch(photo['id']) }
        FixTicketService.event!(ticket, member, 'slack_photo', photos: photos, submission_digest: source,
          note: message['text'].to_s.strip.first(10_000).presence)
        imported = true
      end
      return unless imported
      FixTicketService.enqueue(ticket)
      nil
    end

    def failure_summary(failures)
      failures.group_by { |_, reason| reason }.map do |reason, entries|
        "#{entries.one? ? 'Photo' : 'Photos'} #{entries.map(&:first).join(', ')} failed to upload. #{reason}".strip
      end.join(' ')
    end

    def notify(user, message)
      return if user.blank? || Service::SlackConnector.safe_channel(user) != user
      member = SlackUser.where(slack_id: user).first&.member
      return unless member && !member.direct_notifications_suppressed?
      Service::SlackConnector.client.chat_postMessage(channel: user, text: message, unfurl_links: false, unfurl_media: false)
    rescue StandardError => error
      Rails.logger.warn("[FixTicketPhotos] private notice unavailable: #{error.class}")
    end

    def read(ticket, id)
      raise Error::NotFound.new unless PHOTO_ID.match?(id.to_s)
      event = FixTicketEvent.where(ticket_id: ticket.id, 'photos.id' => id).first
      photo = event&.photos&.find { |p| p['id'] == id && p['status'] == 'ready' }
      raise Error::NotFound.new unless photo
      file = encryptor.decrypt_and_verify(photo.fetch('file'), purpose: "#{ticket.id}/#{id}")
      raise ToolPhotoFile::Unavailable if file.blank?
      ToolPhotoFile.download(file)
    rescue ActiveSupport::MessageEncryptor::InvalidMessage
      raise ToolPhotoFile::Unavailable
    rescue ToolPhotoFile::Missing
      deleted(file)
      raise
    end

    def deleted(file_id)
      return unless file_id.is_a?(String) && file_id.present?
      digest = Digest::SHA256.hexdigest(file_id)
      FixTicketEvent.collection.update_many({ 'photos.digest' => digest },
        { '$set' => { 'photos.$[photo].status' => 'unavailable' },
          '$unset' => { 'photos.$[photo].file' => '', 'photos.$[photo].digest' => '' } },
        array_filters: [{ 'photo.digest' => digest }])
    end
  end
end
