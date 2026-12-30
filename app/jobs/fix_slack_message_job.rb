class FixSlackMessageJob < ApplicationJob
  queue_as :slack
  self.log_arguments = false
  retry_on StandardError, wait: :polynomially_longer, attempts: 4

  # Keep only the fields needed for an original message share or a human's
  # direct photo reply. In particular, never enqueue Slack download URLs.
  def self.candidate(team, event)
    return unless FixSlack.workspace?(team) && event['channel'].to_s.match?(/\A[CG][A-Z0-9]+\z/)
    changed = event['subtype'] == 'message_changed'
    return if changed && event['thread_ts'].present?
    message = changed ? event['message'] : event
    return unless message.is_a?(Hash) && FixSlack.human_message?(message, team)
    return unless message['user'].to_s.match?(/\A[UW][A-Z0-9]+\z/) && message['ts'].present?

    shares = Array(message['attachments']).select do |attachment|
      attachment.is_a?(Hash) && (attachment['is_share'] == true || attachment['is_msg_unfurl'] == true)
    end
    result = message.slice('ts', 'thread_ts', 'user').merge('channel' => event['channel'])
    if message['thread_ts'].present?
      return if changed || shares.any? || message['ts'] == message['thread_ts'] || message['files'].blank?
      result.merge('text' => message['text'], 'files' => files(message, %w[id user mimetype]))
    elsif shares.one?
      # Slack may supply the preview only in a later message_changed event.
      share = shares.first
      return unless FixSlack.human_message?(share, team)
      source = share.slice('ts', 'channel_id', 'author_id', 'text')
      source['files'] = files(share, %w[id user name mimetype filetype permalink])
      result.merge('share' => source)
    end
  end

  def self.files(message, fields)
    Array(message['files']).grep(Hash).map { |file| file.slice(*fields) }
  end

  def perform(team, message)
    return unless FixSlack.workspace?(team)
    configured = SystemConfig.slack_tickets_channel
    return if configured.blank?
    channel = Service::SlackConnector.find_channel_id(configured)
    return unless channel.present? && channel == message['channel']

    if message['thread_ts'].present?
      FixTicketPhotos.import_reply!(team: team, message: message)
    elsif message['share'] && Service::SlackConnector.message_destination_mode == 'production'
      rm = Service::SlackConnector.find_channel_id(Service::SlackConnector.resource_managers_channel)
      return unless rm.to_s.match?(/\A[CG][A-Z0-9]+\z/) && channel != rm
      FixSlackDraft.invite(team, message['share'])
    end
  end
end
