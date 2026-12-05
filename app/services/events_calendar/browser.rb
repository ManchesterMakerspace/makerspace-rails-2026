module EventsCalendar
  class Browser
    LIMIT = 50
    GOOGLE_FIELDS = %w[name summary venue_label starts_at ends_at timezone date_start date_end public_url visibility status etag shop_id].freeze

    def initialize(actor)
      @actor = actor
    end

    def list(params)
      google = params[:google] != 'false' && GoogleEvent.calendar_id.present?
      eb = params[:eventbrite] != 'false'
      filters = EventbriteIntegration::HistoryQuery.event_filter(params)
      org = params[:organization_id].presence
      raise Error::Forbidden.new if org && !EventbriteIntegration::Configuration.organization_allowed?(org)
      return [[], 0] unless eb || google
      common = []
      common << { '$match' => filters } if filters.any?
      common << { '$match' => { name: /#{Regexp.escape(params[:search].to_s.first(100))}/i } } if params[:search].present?
      common << { '$match' => { status: params[:status] } } if params[:status].present?
      common << { '$match' => { organization_id: org } } if org
      pipeline = [{ '$match' => eb ? eventbrites.selector : { _id: nil } }] + common + [{ '$set' => { source: 'Eventbrite' } }]
      if google
        occurrences = [{ '$match' => SilentReminders.staff_google.selector }] + common
        if eb
          occurrences += [{ '$lookup' => { from: EventbriteEvent.collection_name.to_s,
            localField: 'eventbrite_event_id', foreignField: '_id', pipeline: [{ '$match' => eventbrites.selector }],
            as: 'linked' } }, { '$match' => { 'linked.0' => { '$exists' => false } } }]
        end
        occurrences << { '$unset' => 'linked' } if eb
        occurrences << { '$set' => { source: 'Google' } }
        pipeline << { '$unionWith' => { coll: GoogleEvent.collection_name.to_s, pipeline: occurrences } }
      end
      offset = [(params[:page_num] || params[:pageNum]).to_i, 0].max * LIMIT
      result = EventbriteEvent.collection.aggregate(pipeline + [{ '$facet' => {
        total: [{ '$count' => 'size' }], records: [{ '$sort' => { starts_at: 1, _id: 1 } },
          { '$skip' => offset }, { '$limit' => LIMIT }] } }]).first
      rows = result.fetch('records')
      ids = rows.filter_map { |r| r['_id'] if r['source'] == 'Eventbrite' }
      links = GoogleEvent.calendar_id && ids.any? ? GoogleEvent.visible.in(eventbrite_event_id: ids)
        .only(:eventbrite_event_id, :creator_id, :portal_state).order_by(id: 1).to_a.group_by(&:eventbrite_event_id) : {}
      creator_ids = rows.filter_map { |r| r['creator_id'] } + links.values.flatten.filter_map(&:creator_id)
      @creators = Member.in(id: creator_ids.uniq).only(:firstname, :lastname).index_by(&:id) unless creator_ids.empty?
      data = rows.map do |raw|
        if raw['source'] == 'Google'
          present(GoogleEvent.instantiate(raw.except('source', 'linked')))
        else
          present_eventbrite(EventbriteEvent.instantiate(raw.except('source')), links[raw['_id']]&.first, google)
        end
      end
      [data, result.dig('total', 0, 'size') || 0]
    end

    def detail(source, id, combined)
      if source == 'Google'
        row = SilentReminders.staff_google.where(id: id).first if GoogleEvent.calendar_id
        return present(row) if row
      elsif source == 'Eventbrite'
        row = eventbrites.where(id: id).first
        if row
          google = GoogleEvent.visible.where(eventbrite_event_id: row.id).order_by(id: 1).first if GoogleEvent.calendar_id
          tickets = EventbriteTicketClass.where(organization_id: row.organization_id, event_id: row.eventbrite_id)
          return present_eventbrite(row, google, combined).merge('ticketClasses' => EventbriteIntegration::Presenter.many(tickets))
        end
      end
      nil
    end

    def present(row)
      row.attributes.slice(*GOOGLE_FIELDS).transform_keys { |k| k.camelize(:lower) }
        .merge('id' => row.id.to_s, 'source' => 'Google', 'sources' => ['Google'], 'portalState' => row.portal_state,
          'shopId' => row.shop_id&.to_s).merge(creator(row))
    end

    private

    def eventbrites
      @eventbrites ||= SilentReminders.staff_eventbrites(
        EventbriteIntegration::Configuration.scope_organizations(EventbriteEvent.where(:series_parent.ne => true))
      )
    end

    def creator(row)
      return {} unless row&.creator_id
      { 'creatorId' => row.creator_id.to_s, 'creatorName' => (@creators ? @creators[row.creator_id] : Member.find(row.creator_id))&.fullname,
        'editId' => row.editable_by?(@actor) && !row.draft? ? row.id.to_s : nil }
    end

    def present_eventbrite(row, google, combined)
      row.attributes.slice(*EventbriteIntegration::Presenter::FIELDS, 'summary', 'venue_label', 'public_url')
        .transform_keys { |k| k.camelize(:lower) }.merge('id' => row.id.to_s, 'source' => 'Eventbrite',
          'sources' => google && combined ? %w[Eventbrite Google] : ['Eventbrite']).merge(creator(google))
    end
  end
end
