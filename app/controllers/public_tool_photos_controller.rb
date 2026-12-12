class PublicToolPhotosController < ActionController::Base
  include CatalogUnavailable

  def show
    response.set_header('Cache-Control', 'no-store')
    tool, = PublicCatalog.tool(params[:id], photos: true)
    gallery = ToolPhotos.new(tool)
    photo = gallery.find(params[:key]) if params[:key] == gallery.daily_id
    raise PublicCatalog::Unavailable unless photo

    bytes = gallery.read(photo, public_image: true)
    response.set_header('Cache-Control', 'public, max-age=604800, s-maxage=604800, must-revalidate')
    send_data bytes, type: 'image/jpeg', disposition: 'inline'
  rescue ToolPhotoFile::Missing
    response.set_header('Cache-Control', 'no-store')
    remaining, = PublicCatalog.tool(params[:id], photos: true)
    url = ToolPhotos.new(remaining).daily_url
    return head :not_found unless url && url != request.path
    redirect_to url, status: :found
  rescue ToolPhotoFile::Unavailable
    response.set_header('Cache-Control', 'no-store')
    head :service_unavailable
  end
end
