require 'open3'
require 'net/http'

# Galleries use private uploads. Ticket photos can also be shared in a thread.
class ToolPhotoFile
  class Missing < StandardError; end
  class Unavailable < StandardError; end
  class Invalid < StandardError; end

  MAX_BYTES = 10.megabytes

  def self.normalize(encoded)
    raise Invalid unless encoded.is_a?(String) && encoded.bytesize.between?(1, 4 * ((MAX_BYTES + 2) / 3))
    bytes = Base64.strict_decode64(encoded)
    raise Invalid if bytes.bytesize > MAX_BYTES
    python = Gem.win_platform? ? 'python' : (File.exist?('/usr/bin/python3') ? '/usr/bin/python3' : 'python3')
    jpeg, _, status = Open3.capture3(python, Rails.root.join('scripts/tool_photo.py').to_s,
      stdin_data: bytes, binmode: true)
    raise Invalid if status.exitstatus == 2
    raise Unavailable unless status.success? && jpeg.bytesize.between?(1, MAX_BYTES)
    jpeg
  rescue ArgumentError
    raise Invalid
  rescue SystemCallError
    raise Unavailable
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
    raise Unavailable if ENV['SLACK_BOT_TOKEN'].blank?
    klass.new(token: ENV.fetch('SLACK_BOT_TOKEN'), timeout: 8, open_timeout: 3)
  end

  def self.upload(bytes, filename: 'tool.jpg', **destination, &on_allocate)
    uploader = on_allocate ? client(UploadClient) : client
    uploader.on_allocate = on_allocate if on_allocate
    result = uploader.files_upload_v2(filename: filename, content: bytes, **destination)
    id = result['files']&.first&.fetch('id', nil)
    raise Unavailable unless result['ok'] && id.present?
    id
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] upload failed: #{e.class}")
    raise Unavailable, 'Slack upload failed', cause: nil
  end

  def self.verify(id)
    file = client.files_info(file: id)['file']
    raise Unavailable unless file && file['id'] == id
    raise Missing if file['is_deleted'] || file['mode'] == 'tombstone' || file['file_access'] == 'file_deleted'
    file
  rescue Slack::Web::Api::Errors::SlackError => e
    raise Missing if %w[file_deleted file_not_found].include?(e.message)
    raise Unavailable, 'Slack lookup failed', cause: nil
  rescue Faraday::Error, IOError, SystemCallError, Timeout::Error
    raise Unavailable, 'Slack unavailable', cause: nil
  end

  def self.download(id)
    file = verify(id)
    data = download_bytes(file, ['image/jpeg'])
    raise Unavailable unless data.start_with?("\xFF\xD8".b) && data.end_with?("\xFF\xD9".b)
    data
  end

  def self.import(id, author)
    file = verify(id)
    unless author.present? && file['user'] == author && !file['is_external'] &&
        file['size'].to_i.between?(1, MAX_BYTES) && %w[image/jpeg image/png].include?(file['mimetype'])
      raise Invalid
    end
    normalize(Base64.strict_encode64(download_bytes(file, [file['mimetype']])))
  end

  def self.download_bytes(file, types)
    url = URI(file['url_private_download'].to_s)
    raise Unavailable unless url.is_a?(URI::HTTPS) && url.host == 'files.slack.com' && url.port == 443 && !url.userinfo

    data = ''.b
    Net::HTTP.start(url.host, url.port, use_ssl: true, open_timeout: 3, read_timeout: 6) do |http|
      http.get(url.request_uri, 'Authorization' => "Bearer #{ENV.fetch('SLACK_BOT_TOKEN')}") do |chunk|
        raise Unavailable if data.bytesize + chunk.bytesize > MAX_BYTES
        data << chunk
      end.tap do |response|
        raise Unavailable unless response.is_a?(Net::HTTPSuccess) && types.include?(response.content_type)
      end
    end
    data
  rescue Missing
    raise
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] download failed: #{e.class}")
    raise Unavailable, 'Slack download failed', cause: nil
  end
  private_class_method :download_bytes
end
