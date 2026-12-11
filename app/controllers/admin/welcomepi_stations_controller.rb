class Admin::WelcomepiStationsController < AdminController
  before_action { raise Error::Forbidden unless is_admin? }

  def index
    render json: WelcomepiStation.order_by(name: :asc).map(&:public_attributes), adapter: nil
  end

  def create
    mutate('created')
  end

  def update
    mutate('updated')
  end

  def replace_token
    mutate('token_replaced')
  end

  def destroy
    mutate('deleted')
  end

  private

  def mutate(event)
    result = WelcomepiStation.with_session do |session|
      station = nil
      session.with_transaction do
        raise Error::NotFound if event != 'created' && !BSON::ObjectId.legal?(params[:id].to_s)
        station = event == 'created' ? WelcomepiStation.new(created_at: Time.current) : WelcomepiStation.find(params[:id])
        raise Error::NotFound unless station
        before = station.persisted? ? audit_fields(station) : {}
        unless station.new_record?
          raise Error::Conflict, 'Station changed. Reload before saving.' unless station.revision.to_s == params[:revision].to_s
          station.revision += 1
        end
        if event == 'deleted'
          station.destroy!
        else
          if event == 'created' || (event == 'updated' && params.key?(:name))
            name = params[:name]
            raise Error::UnprocessableEntity, 'Enter a station name.' unless name.is_a?(String) && name.strip.present?
            station.name = name.strip
          end
          station.grants = validate_grants(station.grants) if %w[created updated].include?(event) && params.key?(:grants)
          if %w[created token_replaced].include?(event)
            token = params[:token]
            raise Error::UnprocessableEntity, 'Enter a token of 64 hexadecimal characters.' unless WelcomepiStation.valid_token?(token)
            digest = Digest::SHA256.hexdigest(token)
            raise Error::UnprocessableEntity, 'Enter a different token.' if station.token_digest == digest
            station.token_digest = digest
          end
          station.modified_at = Time.current
          station.save!
        end
        after = event == 'deleted' ? {} : audit_fields(station)
        audit = Service::AuditLogger.log(log_type: 'portal', event_type: "welcomepi_station_#{event}", actor: current_member,
          resource_type: 'WelcomepiStation', resource_id: station.id, before_snapshot: before, after_snapshot: after,
          message_details: "#{station.name}: #{event.tr('_', ' ')}")
        raise 'Could not record station audit' unless audit
      end
      station
    end
    return head :no_content if event == 'deleted'
    render json: result.public_attributes, adapter: nil, status: event == 'created' ? :created : :ok
  rescue Mongo::Error::OperationFailure => e
    raise unless e.code == 11000
    render json: { error: 'Station name or token already in use.' }, status: :unprocessable_entity
  end

  def audit_fields(station)
    station.public_attributes.slice(:name, :grants, :revision)
  end

  def validate_grants(previous)
    rows = params[:grants]
    invalid = -> { raise Error::UnprocessableEntity, 'Select an enabled shop and its tools, or the entire shop.' }
    invalid.call unless rows.is_a?(Array)
    result = rows.map do |row|
      invalid.call unless row.respond_to?(:permit)
      shop = row[:shop_id].to_s
      tools = row[:tool_ids]
      whole = row[:whole_shop]
      invalid.call unless BSON::ObjectId.legal?(shop) && [true, false].include?(whole) && tools.is_a?(Array) &&
        tools.all? { |id| id.is_a?(String) && BSON::ObjectId.legal?(id) } && whole == tools.empty?
      grant = { 'shop_id' => shop, 'whole_shop' => whole, 'tool_ids' => tools.uniq.sort }
      # An unavailable old grant remains removable, including tool by tool.
      old = previous.find { |g| g['shop_id'] == shop }
      unless old && old['whole_shop'] == whole && (grant['tool_ids'] - old['tool_ids']).empty?
        invalid.call unless Shop.where(id: shop, :disabled.ne => true).exists?
        added = grant['tool_ids'] - Array(old && old['tool_ids'])
        invalid.call unless Tool.where(shop_id: shop, :id.in => added, :disabled.ne => true).count == added.size
      end
      grant
    end
    invalid.call unless result.pluck('shop_id').uniq.size == result.size
    result.sort_by { |g| g['shop_id'] }
  end
end
