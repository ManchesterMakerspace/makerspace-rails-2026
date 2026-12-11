class WelcomepiReservationsController < ActionController::API
  before_action :no_store
  before_action :authenticate_station

  rescue_from ActionController::ParameterMissing do
    render json: { error: 'Missing scan data' }, status: :bad_request
  end
  rescue_from Error::Forbidden do |error|
    render json: { error: error.message }, status: :forbidden
  end
  rescue_from Error::Conflict do |error|
    render json: { error: error.message }, status: :conflict
  end
  rescue_from Error::UnprocessableEntity do |error|
    render json: { error: error.message }, status: :conflict
  end

  def preview
    render json: attendance.preview, adapter: nil
  end

  def confirm
    render json: attendance.confirm(params.require(:confirmation_token)), adapter: nil
  end

  def station
    rows = display_rows(scoped: true)
    render json: { id: @device.id.to_s, revision: @device.revision, scope: @scope, reservations: rows }, adapter: nil
  end

  def display
    owner = ReservationAttendance.verified_card(params[:card_uid]).member_id if params.key?(:card_uid)
    render json: display_rows(owner: owner), adapter: nil
  end

  private

  def display_rows(scoped: false, owner: nil)
    now = Time.current
    criteria = Reservation.blocking.where(:end_at.gt => now, :start_at.lt => display_until(now))
    criteria = criteria.where(member_id: owner) if owner
    rows = ReservationReadCache.rows(criteria, now: now, upcoming_only: true)
    rows.select! { |r| WelcomepiStation.matches?(r, @scope) } if scoped
    return [] if rows.empty?
    names = Member.where(:id.in => rows.map(&:member_id).uniq, merged_at: nil).pluck(:id, :firstname, :lastname)
      .to_h { |id, first, last| [id, [first, last.presence && "#{last[0]}."].compact.join(' ')] }
    shop_query = Shop.where(:id.in => rows.map(&:shop_id).uniq)
    tool_query = Tool.where(:id.in => rows.flat_map(&:tool_ids).uniq)
    unless owner
      shop_query = shop_query.where(:disabled.ne => true)
      tool_query = tool_query.where(:disabled.ne => true)
    end
    shops = shop_query.pluck(:id, :name).to_h
    tools = tool_query.pluck(:id, :shop_id, :name)
      .to_h { |id, shop, name| [id.to_s, [shop, name]] }
    rows.map do |r|
      resource_names = r.tool_ids.filter_map do |id|
        pair = tools[id.to_s]
        pair.last if shops.key?(r.shop_id) && pair && pair.first == r.shop_id
      end
      { title: r.title, owner: names[r.member_id] || 'Member', resources: ([shops[r.shop_id]] + resource_names).compact.join(' · '),
        status: r.status, start: r.start_at.iso8601(3), end: r.end_at.iso8601(3), checkedIn: r.checked_in_at.present?, inScope: WelcomepiStation.matches?(r, @scope) }
    end
  end

  def display_until(now)
    hours = Float(params.fetch(:hours, 8))
    raise ArgumentError unless hours.finite? && hours.positive?
    now + hours.hours
  rescue ArgumentError, RangeError, TypeError
    raise ActionController::BadRequest, 'Invalid reservation horizon'
  end

  def authenticate_station
    token = request.authorization.to_s[/\ABearer ([^\s]+)\z/, 1]
    @device = WelcomepiStation.authenticate(token)
    config = @device&.configuration
    return head :unauthorized unless config
    @scope = WelcomepiStation.effective_scope(config.fetch(:grants))
  end

  def attendance
    # The server owns the scope. Reject obsolete callers supplying local names.
    uid = params.require(:card_uid)
    raise Error::Forbidden, 'Station scope is managed in Portal Settings' if params.key?(:tools) || params.key?(:shops)
    ReservationAttendance.new(@device, @scope, uid)
  end
end
