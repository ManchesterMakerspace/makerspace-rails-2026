class WelcomepiDirectoryController < ActionController::API
  before_action do
    no_store
    token = request.authorization.to_s[/\ABearer ([^\s]+)\z/, 1]
    head :unauthorized unless WelcomepiStation.authenticate(token)
  end

  rescue_from Mongo::Error, WelcomepiDirectory::Unverified do
    head :service_unavailable
  end
  rescue_from WelcomepiDirectory::HistoryExpired do
    head :gone
  end
  rescue_from ArgumentError, ActionController::ParameterMissing do
    head :bad_request
  end

  def show
    render json: WelcomepiDirectory.new.head, adapter: nil
  end

  def changes
    after, target = %i[after target].map do |key|
      value = params.require(key)
      raise ArgumentError unless value.is_a?(String) && /\A\d{1,19}\z/.match?(value)
      Integer(value, 10)
    end
    generation = params.require(:generation)
    raise ArgumentError unless generation.is_a?(String)
    render json: WelcomepiDirectory.new.changes(generation, after, target), adapter: nil
  end
end
