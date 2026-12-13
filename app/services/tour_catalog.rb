# Public map and tool projections. Even managers get the public catalog here.
class TourCatalog
  FLOORS = %w[1 2].freeze
  TOOL_FIELDS = %i[id name shop_id location_id disabled description requestor_annotation photos open
    out_of_service reservable prerequisite_ids reservation_prerequisite_tool_ids
    checkout_training_plan_url wiki_url].freeze

  def map
    palette = Service::GoogleWorkspace.cached_calendar_palette
    locations = Location.where(:shop_id.in => shops.keys)
      .only(:id, :shop_id, :parent_id, :floor_name, :kind, :x_pct, :y_pct, :shape_points, :icon)
      .index_by(&:id)
    markers = visible_tools.only(:id, :name, :shop_id, :location_id)
      .collation(locale: 'en', strength: 2).order_by(name: :asc, id: :asc).map do |tool|
        location = locations[tool.location_id]
        location = nil unless location&.shop_id == tool.shop_id
        { id: tool.id.to_s, name: tool.name, shopId: tool.shop_id.to_s,
          locationId: location&.id&.to_s, floorName: floor(tool.shop_id, location) }
      end
    by_location = markers.group_by { |tool| tool[:locationId] }

    {
      shops: shops.values.map do |shop|
        { id: shop.id.to_s, name: shop.name, floorName: shop.floor_name,
          color: palette.fetch(shop.color_id.to_s, MapColors::DEFAULT_SHOP) }
      end,
      locations: locations.values.filter_map do |location|
        next unless FLOORS.include?(floor(location.shop_id, location))

        location_fields(location, locations[location.parent_id], by_location.fetch(location.id.to_s, []))
      end,
      tools: markers
    }
  end

  def tool(id, viewer)
    raise PublicCatalog::Unavailable unless BSON::ObjectId.legal?(id.to_s)

    fields = viewer ? TOOL_FIELDS + [:gdrive_id] : TOOL_FIELDS
    tool = visible_tools.where(id: id).only(*fields).first
    raise PublicCatalog::Unavailable unless tool

    shop = shops.fetch(tool.shop_id)
    checkout_ids = Array(tool.prerequisite_ids).map(&:to_s).reject(&:blank?).uniq
    reservation_ids = tool.reservable ? tool.effective_reservation_prerequisite_ids : []
    names = prerequisite_names(tool, checkout_ids | reservation_ids)
    {
      id: tool.id.to_s, name: tool.name, shopName: shop.name, description: tool.description,
      requestorAnnotation: tool.effective_requestor_annotation, photoUrl: ToolPhotos.new(tool).daily_url,
      open: tool.open, outOfService: !!tool.out_of_service, shopOutOfService: !!shop.out_of_service,
      reservable: tool.reservable, prerequisiteNames: names.values_at(*checkout_ids),
      reservationPrerequisiteNames: names.values_at(*reservation_ids),
      checkoutTrainingPlanUrl: safe_url(tool.checkout_training_plan_url), wikiUrl: safe_url(tool.effective_wiki_url),
      bounties: bounties(tool, viewer)
    }.merge(member_fields(tool, viewer))
  end

  private

  def shops
    @shops ||= Shop.where(:disabled.ne => true).only(:id, :name, :floor_name, :color_id, :out_of_service)
      .collation(locale: 'en', strength: 2).order_by(name: :asc, id: :asc)
      .select { |shop| FLOORS.include?(shop.floor_name) }.index_by(&:id)
  end

  # A shop can have locations on other floors. Apply the same exclusions to
  # the marker list, direct links and prerequisite names. Unplaced tools stay.
  def visible_tools
    @visible_tools ||= Tool.where(:disabled.ne => true, :shop_id.in => shops.keys,
      :location_id.nin => Location.where(:shop_id.in => shops.keys, floor_name: 'B').pluck(:id))
  end

  def floor(shop_id, location)
    location&.floor_name.presence || shops.fetch(shop_id).floor_name
  end

  def location_fields(location, parent, tools)
    shop_id = location.shop_id
    floor_name = floor(shop_id, location)
    parent = nil unless parent&.shop_id == shop_id && floor(shop_id, parent) == floor_name
    shape = PublicCatalog.location_geometry(location)&.fetch(:shape, nil)
    {
      id: location.id.to_s, shopId: shop_id.to_s, parentId: parent&.id&.to_s, floorName: floor_name,
      kind: MapColors::KIND.key?(location.kind) ? location.kind : 'other',
      xPct: location.x_pct, yPct: location.y_pct, shapePoints: shape&.map { |x, y| { x: x, y: y } },
      icon: location.icon.presence_in(Location::ICONS),
      toolIds: tools.pluck(:id), toolNames: tools.pluck(:name)
    }
  end

  def prerequisite_names(tool, ids)
    names = Hash.new('Unavailable tool')
    names[tool.id.to_s] = tool.name
    other_ids = (ids - names.keys).select { |id| BSON::ObjectId.legal?(id) }
    if other_ids.any?
      visible_tools.where(:id.in => other_ids).pluck(:id, :name).each { |id, name| names[id.to_s] = name }
    end
    names
  end

  def safe_url(value)
    url = PublicCatalog.safe_url(value)
    url if url && URI.parse(url).userinfo.nil?
  end

  def bounties(tool, viewer)
    board_url = '/volunteer/bounties' unless viewer || VolunteerFeedAccess.token_protected?
    VolunteerTaskAvailability.for_tool(tool, viewer).map do |task|
      { title: task.title, url: viewer ? "/volunteer/tasks/#{task.id}" : board_url }
    end
  end

  def member_fields(tool, viewer)
    return {} unless viewer

    checked_out = ToolCheckout.valid_at.where(member_id: viewer.id, tool_id: tool.id).exists?
    fields = { checkedOut: checked_out }
    fields[:requestCheckoutUrl] = "/tools/#{tool.id}/request-checkout" unless tool.open || checked_out
    if tool.gdrive_id.present? && Service::MemberProvisioning.provisioning_status(viewer).dig(:google_drive, :status) == 'complete'
      fields[:gdriveId] = tool.gdrive_id
    end
    fields
  end
end
