# A machine-only endpoint. Never authenticate a request with portal cookies.
class LedgerToolPhotosController < ActionController::API
  def create
    response.set_header('Cache-Control', 'no-store')
    return head :unauthorized unless signed?
    return head :unsupported_media_type unless request.media_type == 'application/json'
    id = request.path_parameters[:id]
    body = request.request_parameters.with_indifferent_access
    tool = Tool.where(id: id).first if BSON::ObjectId.legal?(id.to_s)
    return head :not_found unless tool && tool.shop
    return head :conflict unless tool.shop_id.to_s == body[:shop_id]
    return head :conflict if tool.disabled? || tool.out_of_service? || tool.shop.disabled? || tool.shop.out_of_service?
    return head :unprocessable_entity unless body[:quest_id].is_a?(String) && body[:quest_id].present?
    gallery = ToolPhotos.new(tool)
    photo_id = gallery.add(body[:image_base64], request_id: body[:submission_id])
    render json: { photoId: photo_id }, status: :created
  rescue ToolPhotoFile::Invalid
    head :unprocessable_entity
  rescue ToolPhotoFile::Unavailable, Error::UnprocessableEntity
    head :service_unavailable
  rescue Error::Conflict
    head :conflict
  end

  private

  def signed?
    secret = ENV['LEDGER_TOOL_PHOTO_SECRET']
    timestamp = request.headers['X-Ledger-Timestamp'].to_s
    return false if secret.blank? || !timestamp.match?(/\A\d{10}\z/) || (Time.now.to_i - timestamp.to_i).abs > 300

    payload = [timestamp, request.request_method, request.path, request.raw_post].join("\n")
    signature = OpenSSL::HMAC.hexdigest('SHA256', secret, payload)
    ActiveSupport::SecurityUtils.secure_compare(signature, request.headers['X-Ledger-Signature'].to_s)
  end
end
