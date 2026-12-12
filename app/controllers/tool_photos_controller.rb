class ToolPhotosController < AuthenticationController
  before_action :load_gallery
  rescue_from ToolPhotoFile::Invalid do
    render json: { error: 'Choose a JPEG or PNG up to 10 MiB and 25 megapixels.' }, status: :unprocessable_entity
  end
  rescue_from ToolPhotoFile::Unavailable do
    render json: { error: 'Photo service unavailable. Please retry.' }, status: :service_unavailable
  end
  rescue_from ToolPhotoFile::Missing do
    head :not_found
  end

  def create
    raise Error::Forbidden.new('You cannot add photos to this tool') unless @policy.upload?(@tool)
    id = @gallery.add(params[:image_base64], request_id: params[:upload_id], actor: current_member)
    render json: { photoId: id }, status: :created
  end

  def show
    photo = @gallery.find(params[:photo_id])
    return head :not_found unless photo
    send_data @gallery.read(photo), type: 'image/jpeg', disposition: 'inline'
  end

  def destroy
    raise Error::Forbidden.new('You cannot remove photos from this tool') unless @policy.manage?(@tool)
    photo = @gallery.find(params[:photo_id])
    return head :not_found unless photo && @gallery.remove(photo, actor: current_member)
    head :no_content
  end

  private

  def load_gallery
    response.set_header('Cache-Control', 'private, no-store')
    @tool = Tool.where(id: params[:id]).first if BSON::ObjectId.legal?(params[:id].to_s)
    @policy = ToolPhotoPolicy.new(current_member, approver: CheckoutApprover.find_by(member_id: current_member.id))
    return head :not_found unless @policy.view?(@tool)
    @gallery = ToolPhotos.new(@tool)
  end
end
