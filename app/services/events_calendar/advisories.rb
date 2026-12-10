module EventsCalendar
  class Advisories
    def self.for(row)
      start, finish = row.starts_at, row.ends_at
      shop = Shop.find(row.shop_id) if row.shop_id
      scope = { :starts_at.lt => finish, :ends_at.gt => start }
      events = EventbriteIntegration::Configuration.scope_organizations(EventbriteEvent.where(scope))
        .where(series_parent: false, invalidated_at: nil).to_a
      rows = []
      represented = Set.new
      events.each do |event|
        next unless location_matches?(event.venue_label, shop)
        represented << event.id
        rows << entry('Eventbrite', event.name, event.starts_at, event.ends_at, event.venue_label)
      end
      GoogleEvent.current.where(scope).where(:id.ne => row.id, :status.ne => 'cancelled').each do |event|
        next if represented.include?(event.eventbrite_event_id)
        if event.draft?
          next if shop && event.shop_id && event.shop_id != shop.id
          rows << entry('Google', 'Private event hold', event.starts_at, event.ends_at, nil)
        elsif location_matches?(event.venue_label, shop)
          rows << entry('Google', event.name, event.starts_at, event.ends_at, event.venue_label)
        end
      end
      reservations = Reservation.blocking.where(:start_at.lt => finish, :end_at.gt => start)
      blackouts = ReservationBlackout.all
      if shop
        reservations = reservations.where(shop_id: shop.id)
        blackouts = blackouts.where(shop_id: shop.id)
      end
      ReservationReadCache.rows(reservations).each do |r|
        rows << entry('Reservation', r.title, r.start_at, r.end_at, r.shop&.name)
      end
      blackouts.includes(:shop).each do |b|
        b.occurrences_overlapping(start, finish).each do |window|
          rows << entry('Blackout', b.title, window[:start_at], window[:end_at], b.shop&.name)
        end
      end
      rows.sort_by { |r| r[:startsAt] }
    end

    def self.location_matches?(location, shop)
      !shop || " #{Matching.words(location).join(' ')} ".include?(" #{Matching.words(shop.name).join(' ')} ")
    end

    def self.entry(source, name, start, finish, location)
      { source: source, name: name, startsAt: start, endsAt: finish, location: location }
    end
  end
end
