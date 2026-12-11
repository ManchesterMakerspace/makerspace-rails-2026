# The kiosk previews one explicit operation. Confirmation never toggles whatever
# happens to be active when a delayed request or retry reaches the server.
class ReservationAttendance
  PURPOSE = 'welcomepi-reservation-attendance'

  def initialize(station, scope, uid)
    @device, @scope, @uid = station, scope, uid
    @station = [station.id.to_s, station.revision]
    raise Error::Forbidden, 'Station has no reservation scope' if scope.values.all?(&:empty?)
  end

  def preview
    card = verified_card
    action, bookings, blocked = selection(card.member_id, Time.current)
    result = { action: action, reservations: bookings.map { |r| description(r) }, blocked: blocked }
    return result if bookings.empty?

    claims = { 'id' => BSON::ObjectId.new.to_s, 'station' => @station, 'scope' => @scope,
      'card' => card.id.to_s, 'member' => card.member_id.to_s, 'action' => action,
      'bookings' => bookings.to_h { |r| [r.id.to_s, signature(r)] } }
    result.merge(confirmationToken: verifier.generate(claims, purpose: PURPOSE, expires_in: 45.seconds))
  end

  def confirm(token)
    claims = verifier.verified(token, purpose: PURPOSE) if token.is_a?(String)
    unless claims && claims['station'] == @station && claims['scope'] == @scope
      raise Error::Forbidden, 'Scan confirmation expired or does not match this station'
    end
    shops = claims.fetch('bookings').values.map(&:first)
    receipt = ReservationService.with_shop_locks(shops + ["member-#{claims.fetch('member')}"]) do
      card = verified_card
      unless card.id.to_s == claims['card'] && card.member_id.to_s == claims['member']
        raise Error::Forbidden, 'Member fob no longer matches'
      end
      commit!(claims, card)
    end
    receipt.deliver_release_updates
    receipt.result
  end

  private

  def verifier
    Rails.application.message_verifier(PURPOSE)
  end

  def verified_card
    self.class.verified_card(@uid)
  end

  def self.verified_card(uid)
    raise Error::Forbidden, 'Invalid member fob' unless uid.is_a?(String) && uid.match?(/\A[0-9a-f]{2,32}\z/i)
    matches = Card.where(uid: /\A#{Regexp.escape(uid)}\z/i).limit(2).to_a
    card = matches.first if matches.one?
    member = card&.member
    return card if card&.validity == 'activeMember' && member&.fully_active_unexpired? && member.merged_at.nil?
    raise Error::Forbidden, 'An active member fob is required'
  end

  def selection(owner, now)
    criteria = Reservation.blocking.where(member_id: owner, :end_at.gt => now, :start_at.lte => now + 30.minutes)
    held = ReservationReadCache.rows(criteria, now: now, upcoming_only: true).select { |r| WelcomepiStation.matches?(r, @scope) }
    ongoing = held.select { |r| r.checked_in_at && !r.checked_out_at && r.start_at <= now }
    return ['check_out', ongoing, []] if ongoing.any?

    candidates = held.reject(&:checked_in_at)
    occupied = Reservation.blocking.where(:shop_id.in => candidates.map(&:shop_id).uniq,
      :member_id.ne => owner, :start_at.lte => now, :end_at.gt => now).to_a
    eligible, blocked = [], []
    candidates.each do |r|
      reason = if r.status != 'approved' || !paid?(r)
        'Approval and full payment are required'
      elsif occupied.any? { |other| overlap?(r, other) }
        'Another member has this resource reserved now'
      end
      reason ? blocked << description(r).merge(reason: reason) : eligible << r
    end
    [eligible.any? ? 'check_in' : nil, eligible, blocked]
  end

  def paid?(reservation)
    linked = (Array(reservation.previous_invoice_ids) + [reservation.invoice]).compact.uniq
    invoices = Invoice.any_of({ :id.in => linked }, { reservation_id: reservation.id.to_s })
      .only(:id, :settled_at, :amount).to_a
    (linked - invoices.map { |i| i.id.to_s }).empty? && invoices.all?(&:settled) &&
      invoices.sum { |i| BigDecimal(i.amount.to_s) } >= ReservationFeeService.total(reservation.fee_snapshot)
  end

  def overlap?(a, b)
    a.shop_id == b.shop_id && (a.reservation_scope == 'shop' || b.reservation_scope == 'shop' ||
      (a.tool_ids.map(&:to_s) & b.tool_ids.map(&:to_s)).any?)
  end

  def signature(r)
    [r.shop_id.to_s, r.reservation_scope, r.tool_ids.map(&:to_s).sort, r.start_at.iso8601(3), r.end_at.iso8601(3)]
  end

  def description(r)
    resources = r.reservation_scope == 'shop' ? r.shop.name : "#{r.shop.name} · #{r.tools.pluck(:name).sort.join(', ')}"
    { id: r.id.to_s, resource: resources, endAt: (r.checked_out_at || r.end_at).iso8601(3) }
  end

  def commit!(claims, card)
    receipt = nil
    Reservation.with_session do |session|
      session.with_transaction do
        # Concurrent rotation/deletion must conflict with this Mongo transaction,
        # including when replaying an already committed receipt.
        guarded = WelcomepiStation.collection.update_one({ _id: @device.id, revision: @device.revision },
          { '$inc' => { attendance_guard: 1 } }, session: session)
        raise Error::Forbidden, 'Station authorization changed' unless guarded.matched_count == 1
        device = WelcomepiStation.find(@device.id)
        unless WelcomepiStation.effective_scope(device.grants) == @scope
          raise Error::Forbidden, 'Station resources have changed'
        end
        receipt = ReservationAttendanceReceipt.where(id: claims['id']).first
        next if receipt
        now = Time.at(Time.current.to_r.floor(3)).utc
        card = verified_card
        raise Error::Forbidden, 'Member fob changed' unless card.id.to_s == claims['card'] && card.member_id.to_s == claims['member']
        action, eligible, blocked = selection(card.member_id, now)
        expected = claims.fetch('bookings')
        rows = eligible.select { |r| expected.key?(r.id.to_s) }
        unless action == claims['action'] && rows.to_h { |r| [r.id.to_s, signature(r)] } == expected
          raise Error::Conflict, 'Reservation changed. Please scan both cards again.'
        end
        targets = {}
        rows.each do |r|
          if action == 'check_in'
            r.update!(checked_in_at: now)
          else
            targets[r.id.to_s] = ReservationService.slack_canvas_targets(r).map { |shop, date| [shop, date.iso8601] }
            # At the exact start no positive-length interval was used. Cancel
            # the slot for capacity/calendar while recording the actual departure.
            release = now == r.start_at ? { status: 'cancelled' } : { end_at: now }
            r.update!(**release, original_end_at: r.end_at, checked_out_at: now,
              calendar_sync_status: 'pending', calendar_sync_error: nil)
          end
        end
        result = { action: action, reservations: rows.map { |r| description(r) }, blocked: blocked }
        receipt = ReservationAttendanceReceipt.create!(id: claims['id'], expires_at: targets.empty? ? now + 1.day : nil,
          calendar_targets: targets, result: result.deep_stringify_keys)
      end
    end
    receipt
  end
end
