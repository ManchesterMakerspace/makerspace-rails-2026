require 'rails_helper'

RSpec.describe ReservationAttendance do
  let(:shop) { create(:shop) }
  let(:owner) { create(:member) }
  let(:saw) { create(:tool, shop: shop) }
  let(:lathe) { create(:tool, shop: shop) }
  let(:grants) { { 'shops' => [shop.id.to_s], 'tools' => {} } }
  let(:device) { WelcomepiStation.create!(name: 'Bench', token_digest: 'a' * 64,
    grants: [{ 'shop_id' => shop.id.to_s, 'whole_shop' => true, 'tool_ids' => [] }]) }
  let(:uid) { '01020FAB' }
  subject(:station) { described_class.new(device, grants, uid) }
  before { create(:card, member: owner, uid: uid, validity: 'activeMember') }

  def slot(tool, start: 5.minutes.ago, finish: 1.hour.from_now, member: owner, **attributes)
    create(:reservation, shop: shop, member: member, start_at: start, end_at: finish,
      reservation_scope: 'tools', tool_ids: [tool.id.to_s], **attributes)
  end

  it 'includes the half-hour boundary and checks conflicts against each whole booking' do
    freeze_time do
      own = slot(saw, start: 30.minutes.from_now)
      busy = slot(lathe)
      slot(lathe, member: create(:member), status: 'pending')
      slot(saw, start: 30.minutes.from_now + 1.second)
      expect(station.preview).to include(action: 'check_in', reservations: [include(id: own.id.to_s)],
        blocked: [include(id: busy.id.to_s)])
      create(:reservation, shop: shop, start_at: 10.minutes.ago, end_at: 2.minutes.from_now)
      expect(station.preview[:action]).to be_nil
    end
  end

  it 'only admits approved, paid-up bookings' do
    slot(saw, status: 'pending')
    slot(saw, status: 'unpaid')
    slot(saw, fee_snapshot: [{ 'amount' => 12 }])
    expect(station.preview).to include(action: nil, reservations: [])
    expect(station.preview[:blocked].size).to eq(3)
  end

  it 'rechecks a revoked fob and binds confirmation to its station and owner', :requires_transactions do
    booking = slot(saw)
    token = station.preview.fetch(:confirmationToken)
    other_station = described_class.new(WelcomepiStation.new, grants, uid)
    expect { other_station.confirm(token) }.to raise_error(Error::Forbidden)
    Card.find_by(uid: uid).set(validity: 'lost')
    expect { station.confirm(token) }.to raise_error(Error::Forbidden)
    expect(booking.reload.checked_in_at).to be_nil
  end

  it 'rejects an in-flight confirmation if an admin changes the station grants', :requires_transactions do
    booking = slot(saw)
    token = station.preview.fetch(:confirmationToken)
    WelcomepiStation.find(device.id).update!(revision: device.revision + 1, grants: [])
    expect { station.confirm(token) }.to raise_error(Error::Forbidden)
    expect(booking.reload.checked_in_at).to be_nil
    expect(ReservationAttendanceReceipt.count).to eq(0)
  end

  it 'records early arrival, then truncates all ongoing checked-in bookings once', :requires_transactions do
    freeze_time do
      later = slot(saw, start: 30.minutes.from_now)
      current = slot(lathe)
      scheduled_end = current.end_at
      token = station.preview.fetch(:confirmationToken)
      first = station.confirm(token)
      expect(station.confirm(token)).to eq(first)
      expect([later, current].map { |r| r.reload.checked_in_at }).to all(eq(Time.current))
      expect(later.start_at).to eq(30.minutes.from_now)
      checkout = station.preview
      expect(checkout).to include(action: 'check_out', reservations: [include(id: current.id.to_s)])
      result = station.confirm(checkout.fetch(:confirmationToken))
      expect(station.confirm(checkout.fetch(:confirmationToken))).to eq(result)
      expect(result.fetch('reservations').first['endAt']).to eq(Time.current.utc.iso8601(3))
      expect(current.reload).to have_attributes(original_end_at: scheduled_end, end_at: Time.current,
        checked_out_at: Time.current, fee_snapshot: [])
      expect(Reservation.blocking.where(id: current.id, :end_at.gt => Time.current)).to be_empty
      expect(later.reload.checked_out_at).to be_nil
      expect(station.preview[:action]).to be_nil
    end
  end

  it 'releases a reservation checked out exactly at the booked start', :requires_transactions do
    freeze_time do
      reservation = slot(saw, start: Time.current, checked_in_at: 1.minute.ago)
      station.confirm(station.preview.fetch(:confirmationToken))
      expect(reservation.reload).to have_attributes(checked_out_at: Time.current, status: 'cancelled')
      expect(reservation).to be_valid
    end
  end

  it 'rolls back every booking when the receipt cannot be committed', :requires_transactions do
    rows = [slot(saw), slot(lathe)]
    token = station.preview.fetch(:confirmationToken)
    allow(ReservationAttendanceReceipt).to receive(:create!).and_raise('Interrupted')
    expect { station.confirm(token) }.to raise_error('Interrupted')
    expect(rows.map { |r| r.reload.checked_in_at }).to all(be_nil)
    expect(ReservationAttendanceReceipt.count).to eq(0)
  end

  it 'retains the paid fee and confirms departure even when external scheduling needs recovery', :requires_transactions do
    row = slot(saw, checked_in_at: 2.minutes.ago, fee_snapshot: [{ 'amount' => 12 }])
    invoice = create(:settled_invoice, member: owner, amount: 12, resource_class: 'fee', reservation_id: row.id.to_s)
    row.set(invoice: invoice.id.to_s)
    allow(ReservationService).to receive(:enqueue_external_syncs).and_raise('queue unavailable')
    result = station.confirm(station.preview.fetch(:confirmationToken))
    expect(result.fetch('action')).to eq('check_out')
    expect(row.reload.fee_snapshot).to eq([{ 'amount' => 12 }])
    expect(invoice.reload).to have_attributes(amount: 12, settled: true)
    receipt = ReservationAttendanceReceipt.first
    expect(receipt.expires_at).to be_nil
    expect(receipt.calendar_targets.keys).to eq([row.id.to_s])
    allow(ReservationService).to receive(:enqueue_external_syncs).and_call_original
    ReservationAttendanceReceipt.retry_pending!
    expect(receipt.reload.calendar_targets).to be_empty
    expect(receipt.expires_at).to be_present
  end

  it 'admits only one of two concurrent check-in confirmations', :requires_transactions do
    row = slot(saw)
    tokens = 2.times.map { station.preview.fetch(:confirmationToken) }
    ready, start = Queue.new, Queue.new
    threads = tokens.map do |token|
      Thread.new do
        ready << true
        start.pop
        station.confirm(token).fetch('action')
      rescue Error::Conflict, Error::UnprocessableEntity
        'busy or changed'
      end
    end
    2.times { ready.pop }
    2.times { start << true }
    expect(threads.map(&:value)).to contain_exactly('check_in', 'busy or changed')
    expect(row.reload.checked_out_at).to be_nil
    expect(ReservationAttendanceReceipt.count).to eq(1)
  end
end
