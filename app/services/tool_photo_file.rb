require 'open3'
require 'net/http'

# Only the portal bot's own, private uploads are used as gallery images.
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

  def self.client
    raise Unavailable if ENV['SLACK_BOT_TOKEN'].blank?
    Slack::Web::Client.new(token: ENV.fetch('SLACK_BOT_TOKEN'), timeout: 8, open_timeout: 3)
  end

  def self.upload(bytes)
    result = client.files_upload_v2(filename: 'tool.jpg', content: bytes)
    id = result['files']&.first&.fetch('id', nil)
    raise Unavailable unless result['ok'] && id.present?
    id
  rescue StandardError => e
    message = "[ToolPhoto] upload failed: #{e.class}"
    if e.is_a?(Slack::Web::Api::Errors::MissingScope)
      message << ' Check files:write and files:read on the portal bot and reinstall the Slack app.'
    end
    Rails.logger.warn(message)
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
    url = URI(file['url_private_download'].to_s)
    raise Unavailable unless url.is_a?(URI::HTTPS) && url.host == 'files.slack.com' && url.port == 443 && !url.userinfo

    data = ''.b
    Net::HTTP.start(url.host, url.port, use_ssl: true, open_timeout: 3, read_timeout: 6) do |http|
      http.get(url.request_uri, 'Authorization' => "Bearer #{ENV.fetch('SLACK_BOT_TOKEN')}") do |chunk|
        raise Unavailable if data.bytesize + chunk.bytesize > MAX_BYTES
        data << chunk
      end.tap do |response|
        raise Unavailable unless response.is_a?(Net::HTTPSuccess) && response.content_type == 'image/jpeg'
      end
    end
    raise Unavailable unless data.start_with?("\xFF\xD8".b) && data.end_with?("\xFF\xD9".b)
    data
  rescue Missing
    raise
  rescue StandardError => e
    Rails.logger.warn("[ToolPhoto] download failed: #{e.class}")
    raise Unavailable, 'Slack download failed', cause: nil
  end
end
