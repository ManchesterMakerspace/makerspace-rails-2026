class PublicEventbriteEventsController < ActionController::Base
  def index
    response.set_header('Vary', (response.get_header('Vary').to_s.split(/,\s*/) | ['Accept']).join(', '))
    no_store
    events = EventbriteIntegration::PublicEvents.list(params, html: request.format.html?)
    respond_to do |format|
      format.html do
        render :index, layout: 'public_catalog', locals: { events: events,
          page: { name: 'Upcoming events', show_header_title: true, footer_links: PublicCatalog.footer_links } }
        expires_in 4.hours, public: true
      end
      format.json do
        render json: events, adapter: :attributes
        expires_in 2.hours, public: true
      end
      format.xml do
        render xml: events.to_xml(root: 'events', children: 'event', dasherize: false)
        expires_in 2.hours, public: true
      end
      format.any { head :not_acceptable }
    end
  rescue EventbriteIntegration::PublicEvents::InvalidFilter => e
    respond_to do |format|
      format.html { render plain: e.message, status: :bad_request }
      format.json { render json: { error: e.message }, status: :bad_request }
      format.xml { render xml: { message: e.message }.to_xml(root: 'error'), status: :bad_request }
      format.any { head :not_acceptable }
    end
  end
end
