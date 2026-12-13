module VolunteerFeedAccess
  extend ActiveSupport::Concern

  included do
    before_action :authorize_volunteer_feed
  end

  def self.token_protected?
    enabled = SystemConfig.get('volunteer_bounty_token_enabled') || ENV.fetch('VOLUNTEER_BOUNTY_TOKEN_ENABLED', 'false')
    enabled == 'true'
  end

  private

  def kiosk_view? = request.format.json? && params[:view] == 'welcomepi'

  def station_feed_access?
    return @station_feed_access if defined?(@station_feed_access)
    @station_feed_access = request.format.json? && WelcomepiStation.from_authorization(request.authorization).present?
  end

  def authorize_volunteer_feed
    return unless VolunteerFeedAccess.token_protected?
    no_store
    return if station_feed_access?
    expected = SystemConfig.get('volunteer_bounty_token') || ENV['VOLUNTEER_BOUNTY_TOKEN']
    return if expected.present? && ActiveSupport::SecurityUtils.secure_compare(params[:token].to_s, expected)
    if request.format.json?
      render plain: { error: 'Access denied.' }.to_json, content_type: 'application/json', status: :forbidden
    else
      render plain: 'Access denied.', status: :forbidden
    end
  end
end
