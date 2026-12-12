class WelcomepiEventbriteController < ActionController::API
  before_action do
    no_store
    head :unauthorized unless WelcomepiStation.from_authorization(request.authorization)
  end

  rescue_from Mongo::Error do
    head :service_unavailable
  end

  def agenda
    render json: EventbriteIntegration::Agenda.today, adapter: nil
  end
end
