class Volunteer::LeaderboardController < ApplicationController
  include VolunteerFeedAccess
  skip_before_action :verify_authenticity_token
  skip_before_action :authenticate_member! rescue nil
  skip_after_action :send_messages

  def index
    if request.format.json?
      data = VolunteerFeedCache.fetch(:leaderboard)
      rows = data.fetch(kiosk_view? ? 'kiosk' : 'public')
      if kiosk_view?
        no_store
        rows = rows.first(data.fetch('public').size) unless station_feed_access?
      end
      render plain: rows.to_json, content_type: 'application/json'
    else
      @entries = VolunteerFeeds.leaderboard.fetch('public').map(&:symbolize_keys)
      render 'volunteer/leaderboard/index', layout: false
    end
  end
end
