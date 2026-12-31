require 'open3'
require 'net/http'

# Galleries use private uploads. Ticket photos can also be shared in a thread.
class ToolPhotoFile
  # Provider messages can contain signed upload URLs, credentials and file
  # metadata. Only fixed diagnostics may reach ticket readers or an audit.
  class Failure < StandardError
    REASONS = {
      empty: 'The image is empty.',
      too_large: 'The image exceeds 10 MiB.',
      encoding: 'The image data is incomplete or incorrectly encoded.',
      invalid: 'Choose a readable, still JPEG or PNG up to 10 MiB and 25 megapixels.',
      dimensions: 'The image exceeds 25 megapixels. Resize it and try again.',
      animated: 'The image has multiple frames. Choose a still JPEG or PNG.',
      processing: 'The image processor is unavailable. Try again later.',
      configuration: 'Slack file storage is not configured. Contact an admin.',
      owner: 'Slack could not verify that this file belongs to you.',
      external: 'External Slack files cannot be copied. Attach the image directly.',
      missing: 'The original photo is missing or has expired.',
      download: 'The image could not be downloaded from Slack.',
      lookup: 'Slack could not confirm the uploaded file.',
      timeout: 'Slack timed out. Try again later.',
      connection: 'The portal could not connect to Slack.',
      upload: 'Slack did not confirm the upload.',
      selection: 'The photo selection is invalid. Select the photo again.'
    }.freeze
    SLACK_ERRORS = %w[not_authed invalid_auth token_revoked token_expired account_inactive missing_scope
      no_permission access_denied restricted_action not_allowed_token_type channel_not_found not_in_channel
      is_archived thread_not_found invalid_arguments invalid_arg_name invalid_array_arg invalid_form_data
      file_uploads_disabled file_uploads_except_images_disabled file_type_not_allowed file_too_large
      storage_limit_reached file_not_found file_deleted file_not_found_in_channel upload_failed
      ratelimited rate_limited internal_error service_unavailable request_timeout fatal_error].freeze

    attr_reader :detail

    def initialize(reason = nil)
      @detail = REASONS[reason]
      if (code = self.class.slack_code(reason))
        guidance = case code
        when 'missing_scope' then 'Ask an admin to check the Slack app permissions.'
        when 'not_in_channel', 'channel_not_found' then 'Ask an admin to check bot access to the channel.'
        when 'not_authed', 'invalid_auth', 'token_revoked', 'token_expired' then 'Ask an admin to reconnect Slack.'
        when 'ratelimited', 'rate_limited', 'service_unavailable' then 'Try again later.'
        end
        @detail = ["Slack returned #{code}.", guidance].compact.join(' ')
      end
      super(@detail)
    end

    def self.slack_code(message)
      code = message.to_s.b[/\A[a-z_]+\b/]
      code if SLACK_ERRORS.include?(code)
    end

    def self.transport(error, fallback)
      case error
      when Slack::Web::Api::Errors::SlackError
        slack_code(error.message) || fallback
      when Timeout::Error, Faraday::TimeoutError, Errno::ETIMEDOUT then :timeout
      when Faraday::ConnectionFailed, IOError, SocketError, SystemCallError then :connection
      else fallback
      end
    end
  end
  class Missing < Failure; end
  class Unavailable < Failure; end
  class Invalid < Failure; end

  MAX_BYTES = 10.megabytes

  def self.normalize(encoded)
    raise Invalid, :empty unless encoded.is_a?(String) && !encoded.empty?
    raise Invalid, :too_large if encoded.bytesize > 4 * ((MAX_BYTES + 2) / 3)
    bytes = Base64.strict_decode64(encoded)
    raise Invalid, :too_large if bytes.bytesize > MAX_BYTES
    python = Gem.win_platform? ? 'python' : (File.exist?('/usr/bin/python3') ? '/usr/bin/python3' : 'python3')
    jpeg, _, status = Open3.capture3(python, Rails.root.join('scripts/tool_photo.py').to_s,
      stdin_data: bytes, binmode: true)
    case status.exitstatus
    when 2 then raise Invalid, :invalid
    when 3 then raise Invalid, :dimensions
    when 4 then raise Invalid, :animated
    end
    raise Unavailable, :processing unless status.success? && jpeg.bytesize.between?(1, MAX_BYTES)
    jpeg
  rescue ArgumentError
    raise Invalid, :encoding
  rescue SystemCallError
    raise Unavailable, :processing
  end

  # Expose the allocated ID before the SDK completes (and potentially shares)
  # an upload. A timeout after completion can then be checked without reposting.
  class UploadClient < Slack::Web::Client
    attr_accessor :on_allocate

    def files_getUploadURLExternal(options = {})
      super.tap { |response| on_allocate.call(response[:file_id]) }
    end
  end

  def self.client(klass = Slack::Web::Client)
    raise Unavailable, :configuration if ENV['SLACK_BOT_TOKEN'].blank?
    klass.new(token: ENV.fetch('SLACK_BOT_TOKEN'), timeout: 8, open_timeout: 3)
  end

  def self.upload(bytes, filename: 'tool.jpg', **destination, &on_allocate)
    uploader = on_allocate ? client(UploadClient) : client
    uploader.on_allocate = on_allocate if on_allocate
    result = uploader.files_upload_v2(filename: filename, content: bytes, **destination)
    id = result['files']&.first&.fetch('id', nil)
    raise Unavailable, (Failure.slack_code(result['error']) || :upload) unless result['ok'] && id.present?
    id
  rescue Unavailable
    raise
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] upload failed: #{e.class}")
    raise Unavailable, Failure.transport(e, :upload), cause: nil
  end

  def self.verify(id)
    file = client.files_info(file: id)['file']
    raise Unavailable, :lookup unless file && file['id'] == id
    raise Missing if file['is_deleted'] || file['mode'] == 'tombstone' || file['file_access'] == 'file_deleted'
    file
  rescue Slack::Web::Api::Errors::SlackError => e
    raise Missing, :missing, cause: nil if %w[file_deleted file_not_found].include?(e.message)
    raise Unavailable, Failure.transport(e, :lookup), cause: nil
  rescue Faraday::Error, IOError, SystemCallError, SocketError, Timeout::Error => e
    raise Unavailable, Failure.transport(e, :lookup), cause: nil
  end

  def self.download(id)
    file = verify(id)
    data = download_bytes(file, ['image/jpeg'])
    raise Unavailable unless data.start_with?("\xFF\xD8".b) && data.end_with?("\xFF\xD9".b)
    data
  end

  def self.import(id, author)
    file = verify(id)
    raise Invalid, :owner unless author.present? && file['user'] == author
    raise Invalid, :external if file['is_external']
    raise Invalid, :empty if file['size'].to_i <= 0
    raise Invalid, :too_large if file['size'].to_i > MAX_BYTES
    raise Invalid, :invalid unless %w[image/jpeg image/png].include?(file['mimetype'])
    normalize(Base64.strict_encode64(download_bytes(file, [file['mimetype']])))
  end

  def self.download_bytes(file, types)
    url = URI(file['url_private_download'].to_s)
    raise Unavailable, :download unless url.is_a?(URI::HTTPS) && url.host == 'files.slack.com' && url.port == 443 && !url.userinfo

    data = ''.b
    Net::HTTP.start(url.host, url.port, use_ssl: true, open_timeout: 3, read_timeout: 6) do |http|
      http.get(url.request_uri, 'Authorization' => "Bearer #{ENV.fetch('SLACK_BOT_TOKEN')}") do |chunk|
        raise Unavailable, :too_large if data.bytesize + chunk.bytesize > MAX_BYTES
        data << chunk
      end.tap do |response|
        raise Unavailable, :download unless response.is_a?(Net::HTTPSuccess) && types.include?(response.content_type)
      end
    end
    data
  rescue Failure
    raise
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] download failed: #{e.class}")
    raise Unavailable, Failure.transport(e, :download), cause: nil
  end
  private_class_method :download_bytes
end
