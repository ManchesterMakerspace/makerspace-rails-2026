# Use controlled reasons on every surface. Never copy exception messages, Slack
# payloads, filenames, or request/actor metadata into an anonymous ticket audit.
class FixTicketPhotoFailure
  CLIENT_REASONS = {
    'read' => 'The browser could not read the image.',
    'network' => 'The connection to the portal failed.',
    'response' => 'The portal did not confirm the upload.',
    'too_large' => 'The server rejected the upload as too large.',
    'session' => 'Sign in again and retry the upload.'
  }.freeze
  SELECTION = 'Photo unavailable. Select the photo again.'
  class SelectionUnavailable < Error::UnprocessableEntity; end

  def self.reason(error)
    return error.detail if error.is_a?(ToolPhotoFile::Failure) && error.detail.present?

    case error
    when ToolPhotoFile::Invalid then ToolPhotoFile::Failure::REASONS[:invalid]
    when ToolPhotoFile::Missing then ToolPhotoFile::Failure::REASONS[:missing]
    when ActiveSupport::MessageEncryptor::InvalidMessage then 'The saved photo reference could not be read.'
    when Error::Forbidden then 'You need current membership or permission to add a note to upload photos.'
    when Mongo::Error then 'The portal could not store the photo. Try again later.'
    else 'Photo processing is unavailable. Try again later.'
    end
  end

  def self.record!(stage, reason, ticket_id: nil, position: nil)
    # As with ticket_closed, bypass AuditLogger's Current.actor and IP defaults.
    # A new report can fail before there is a ticket or a stored photo.
    target = ticket_id ? "Ticket ##{ticket_id}" : 'Fix ticket'
    AuditLog.create!(log_type: 'portal', event_type: 'ticket_photo_upload_failed',
      resource_type: ticket_id ? 'FixTicket' : 'FixTicketPhotoUpload',
      resource_id: ticket_id || BSON::ObjectId.new,
      after_snapshot: { 'stage' => stage, 'position' => position, 'reason' => reason }.compact,
      slack_message: "#{target} photo#{" #{position}" if position} failed to upload (#{stage}). #{reason}")
  end
end
