# A signed button refers to a short-lived private draft. Neither the draft text
# nor Slack file URLs travel in the button value or the modal's private_metadata.
class FixSlackDraft
  TTL = 1.day
  PROMPT = 'Someone forwarded your message to Fix Tickets. Would you like to report the problem?'.freeze
  EXPIRED = 'This invitation expired, was dismissed, or belongs to another account. Use /fix new to start a report.'.freeze
  # A pasted file page may also appear in the original message text. Do not
  # silently prefill a link that requires the author's explicit selection.
  FILE_URL = %r{<?https://(?:[a-z0-9-]+\.slack\.com/files(?:-pri)?/|slack-files\.com/)[^\s<>|]+(?:\|[^<>]*)?>?}i

  class << self
    def invite(team, share)
      channel, ts = share.values_at('channel_id', 'ts')
      return unless channel.to_s.match?(/\A[CGD][A-Z0-9]+\z/) && ts.to_s.match?(/\A\d+\.\d+\z/)
      key = Digest::SHA256.hexdigest([team, channel, ts].join('/'))
      return if REDIS.get(redis_key(key))

      source = original(channel, ts)
      return if source && !FixSlack.human_message?(source, team)
      authors = [share['author_id'], source&.dig('user')].compact.uniq
      return unless authors.one? && authors.first.to_s.match?(/\A[UW][A-Z0-9]+\z/)
      author = authors.first
      return unless Service::SlackConnector.safe_channel(author) == author
      member = SlackUser.where(slack_id: author).first&.member
      return unless member && !member.direct_notifications_suppressed?
      return if FixTicket.where(reporter_id: member.id, submission_key: key).exists?
      FixTicketService.capacity!(member)

      token = verifier.generate(key, purpose: purpose(team, author, member), expires_in: TTL)
      blocks = [FixSlack.text_block("#{PROMPT} Review within 24 hours. Only you can submit this draft."),
        { type: 'actions', elements: [
          FixSlack.button('Review ticket', 'review_draft', { token: token }),
          FixSlack.button('Dismiss', 'dismiss_draft', { token: token })
        ] }]
      # Deduplicate by original, including repeated forwards and late unfurls
      # with a new event ID. Reserve before sending to prevent concurrent DMs.
      private_data = FixTicketPhotos.encryptor.encrypt_and_sign(contents(share, source), purpose: redis_key(key), expires_in: TTL)
      return unless REDIS.set(redis_key(key), private_data, nx: true, ex: TTL.to_i)
      message_id = [key[0, 8], key[8, 4], key[12, 4], key[16, 4], key[20, 12]].join('-')
      begin
        Service::SlackConnector.send_slack_message(PROMPT, author, source: name, blocks: blocks, client_msg_id: message_id)
      rescue Slack::Web::Api::Errors::SlackError, Faraday::ConnectionFailed
        # A confirmed rejection can retry. Keep the reservation on an
        # ambiguous timeout so a second worker cannot send another DM.
        REDIS.del(redis_key(key))
        raise
      end
    rescue Error::Forbidden, Error::UnprocessableEntity
      # A person who cannot create a report should not receive an invitation.
      nil
    end

    def fetch!(token, payload, member)
      team, user = payload.dig('team', 'id'), payload.dig('user', 'id')
      key = verifier.verified(token.to_s, purpose: purpose(team, user, member))
      raw = REDIS.get(redis_key(key)) if key
      if raw.blank? || raw == 'closed' || member.direct_notifications_suppressed? ||
          Service::SlackConnector.safe_channel(user) != user
        raise Error::Forbidden.new(EXPIRED)
      end
      draft = FixTicketPhotos.encryptor.decrypt_and_verify(raw, purpose: redis_key(key))
      raise Error::Forbidden.new(EXPIRED) unless draft
      draft.merge('token' => token, 'submission_key' => key)
    rescue ActiveSupport::MessageEncryptor::InvalidMessage
      raise Error::Forbidden.new(EXPIRED)
    end

    def close(draft)
      REDIS.set(redis_key(draft.fetch('submission_key')), 'closed', xx: true, ex: TTL.to_i)
    end

    private

    def verifier = Rails.application.message_verifier('fix_slack_draft')
    def purpose(team, author, member) = [team, author, member.id].join('/')
    def redis_key(key) = "fix_slack_draft/#{key}"

    def original(channel, ts)
      response = Service::SlackConnector.client.conversations_history(channel: channel, latest: ts, inclusive: true, limit: 1)
      # history can return the closest *earlier* message instead.
      Array(response['messages']).find { |message| message['ts'] == ts }
    rescue Slack::Web::Api::Errors::SlackError, Faraday::Error, Timeout::Error
      # A signed Slack preview may still identify the original author.
      nil
    end

    def contents(share, source)
      text = (source&.dig('text').presence || share['text']).to_s
      warnings = []
      if text.match?(FILE_URL)
        text = text.gsub(FILE_URL, '').strip
        warnings << 'Slack file URLs were removed from the description. Review the file choices below.'
      end
      warnings << 'Slack limited the description to 3,000 characters. Edit it to include any missing details.' if text.length > 3000
      photos, links = {}, {}
      # A preview and the original can each contain only part of a file
      # object. Prefer details from history, retaining preview-only metadata.
      files = {}
      (Array(share['files']) + Array(source&.dig('files'))).grep(Hash).each do |file|
        id = file['id'].to_s
        (files[id] ||= {}).merge!(file.compact)
      end
      files.first(10).each do |id, file|
        next unless id.match?(FixTicketPhotos::FILE_ID)
        if !photo?(file) && file['permalink'].blank?
          # A partial preview may contain just an ID. Fetch metadata only.
          # Download and publish nothing until the author submits the form.
          file = file.merge(ToolPhotoFile.verify(id).slice('name', 'filetype', 'mimetype', 'permalink').compact)
        end
        name = file['name'].to_s.strip.presence&.first(75)
        if photo?(file)
          photos[id] = name || "Photo #{photos.size + 1}"
        elsif file['permalink'].to_s.match?(%r{\Ahttps://[a-z0-9-]+\.slack\.com/files/[UW][A-Z0-9]+/#{id}(?:/[\w.%+~-]+)?\z}) &&
            file['permalink'].size <= 2048
          links[id] = { 'url' => file['permalink'], 'label' => name || "File #{links.size + 1}" }
        end
      rescue ToolPhotoFile::Missing, ToolPhotoFile::Unavailable
        next
      end
      if !source || text.blank? || files.size > photos.size + links.size
        warnings << 'Slack may have omitted text or attachments. Complete the description and upload any missing photos below.'
      end
      { 'description' => text.first(3000), 'warnings' => warnings, 'photos' => photos, 'links' => links }
    end

    def photo?(file)
      return %w[image/jpeg image/png].include?(file['mimetype']) if file['mimetype'].present?
      %w[jpg jpeg png].include?(file['filetype']) || file['name'].to_s.match?(/\.(?:jpe?g|png)\z/i)
    end
  end
end
