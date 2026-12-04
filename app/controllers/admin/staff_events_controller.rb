class Admin::StaffEventsController < AdminOrRmController
  rescue_from EventbriteIntegration::HistoryQuery::InvalidFilter do |error|
    render json: { error: error.message }, status: :bad_request
  end
  rescue_from ArgumentError do |error|
    render json: { error: error.message }, status: :unprocessable_entity
  end
  rescue_from EventbriteIntegration::Client::Deferred do |error|
    response.set_header('Retry-After', error.delay.ceil.to_s)
    render json: { error: 'The calendar is busy. Retry in a moment.' }, status: :conflict
  end
  rescue_from EventsCalendar::Conflict do |error|
    render json: { error: error.message }, status: :conflict
  end
  rescue_from Google::Apis::Error, Signet::AuthorizationError do |error|
    status = error.respond_to?(:status_code) && error.status_code == 412 ? :conflict : :bad_gateway
    render json: { error: "Google Calendar: #{error.message}" }, status: status
  end
  rescue_from EventsCalendar::Drafts::AuditError, Mongo::Error, Mongoid::Errors::MongoidError do |error|
    Service::ErrorReporter.notify(error)
    render json: { error: 'Calendar storage failed. Your operation can be retried.' }, status: :service_unavailable
  end

  def index
    rows, total = browser.list(params)
    response.set_header('total-items', total)
    render json: rows, adapter: :attributes
  end

  def show
    result = browser.detail(params[:source], params[:id], params[:combined] == 'true')
    result ? render(json: result) : head(:not_found)
  end

  def drafts
    rows = GoogleEvent.current.where(creator_id: current_member.id, :portal_state.in => %w[creating draft publishing cancelling])
    render json: { drafts: rows.map { |r| browser.present(r) }, enabled: GoogleEvent.calendar_id.present?,
      shops: Shop.order_by(name: 1).map { |s| { id: s.id.to_s, name: s.name } } }
  end

  def create
    respond_with_draft(workflow.create)
  end

  def change
    row = GoogleEvent.where(id: params[:id], calendar_id: GoogleEvent.calendar_id).first if GoogleEvent.calendar_id
    return head(%w[cancel delete].include?(params[:operation]) ? :no_content : :not_found) unless row
    result = workflow.change(row, params[:operation])
    result ? respond_with_draft(result) : head(:no_content)
  end

  private

  def browser = EventsCalendar::Browser.new(current_member)
  def workflow = EventsCalendar::Drafts.new(current_member, params)
  def respond_with_draft(row)
    render json: { event: browser.present(row), conflicts: row.draft? ? EventsCalendar::Advisories.for(row) : [] }
  end
end
