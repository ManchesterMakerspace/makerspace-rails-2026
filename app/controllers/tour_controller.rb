class TourController < ApplicationController
  include CatalogUnavailable

  # The same tool URL serves guests and members. Never reuse a previous
  # viewer's checkout, Drive or bounty links, including during sign-in.
  prepend_before_action { response.set_header('Cache-Control', 'private, no-store') }

  def index
    render json: TourCatalog.new.map
  end

  def tool
    render json: TourCatalog.new.tool(params[:id], current_member)
  end
end
