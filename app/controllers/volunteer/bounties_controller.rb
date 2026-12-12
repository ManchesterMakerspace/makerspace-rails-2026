class Volunteer::BountiesController < ApplicationController
  include VolunteerFeedAccess
  skip_before_action :verify_authenticity_token
  skip_before_action :authenticate_member! rescue nil
  skip_after_action :send_messages

  def index
    if request.format.json?
      data = VolunteerFeedCache.fetch(:bounties)
      rows = VolunteerFeeds.bounty_view(data, kiosk: kiosk_view?, shop: params[:shop])
      render plain: rows.to_json, content_type: 'application/json'
    elsif request.format.xml?
      tasks = VolunteerTask.claimable.where(parent_task_id: nil).order_by(task_number: :asc).to_a
      data = { 'public' => VolunteerFeeds.public_tasks(tasks) }
      rows = VolunteerFeeds.bounty_view(data, kiosk: false, shop: params[:shop])
      render xml: rows.to_xml(root: 'bounties', children: 'bounty')
    else
      render 'volunteer/bounties/index', layout: false
    end
  end
end
