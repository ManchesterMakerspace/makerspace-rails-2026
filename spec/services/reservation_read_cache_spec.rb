require 'rails_helper'

RSpec.describe ReservationReadCache do
  include ReservationReadMeasurement
  let(:store) { ActiveSupport::Cache::RedisCacheStore.new(url: ENV.fetch('REDIS_URL'), namespace: "station-spec-#{SecureRandom.hex(6)}", expires_in: 1.hour) }
  before { allow(Rails).to receive(:cache).and_return(store) }
  let(:shop) { create(:shop) }
  let!(:row) { create(:reservation, shop: shop, start_at: 10.minutes.ago, end_at: 35.minutes.from_now) }
  def current_rows
    described_class.rows(Reservation.blocking.where(shop_id: shop.id, :end_at.gt => Time.current), upcoming_only: true)
  end

  it 'reuses complete records, invalidates on mutation, and expires at the booking end' do
    cold = measure_reservation_reads { expect(current_rows.map(&:id)).to eq([row.id]) }
    warm = measure_reservation_reads { expect(current_rows.map(&:id)).to eq([row.id]) }
    puts "WelcomePi reservation reads cold=#{cold[:commands].size} warm=#{warm[:commands].size}"
    expect(warm[:commands].length).to be < cold[:commands].length
    key = store.send(:normalize_key, described_class.record_key(row.attributes), {})
    expect(REDIS.ttl(key)).to be_within(10).of(35.minutes.to_i)
    row.update!(title: 'Changed title')
    expect(current_rows.map(&:title)).to eq(['Changed title'])
    row.set(calendar_html_link: 'updated')
    expect(current_rows.first.calendar_html_link).to eq('updated')
    row.update!(end_at: Time.current, checked_out_at: Time.current)
    expect(current_rows).to be_empty
    expect(described_class.rows(Reservation.where(id: row.id)).map(&:id)).to eq([row.id])
  end

  it 'warms legacy records on the first read after deployment' do
    Reservation.collection.find(_id: row.id).update_one('$unset' => { cache_revision: 1 })
    described_class.state.find(_id: 'bookings').delete_one
    expect(current_rows.map(&:id)).to eq([row.id])
    expect(measure_reservation_reads { current_rows }[:commands].length).to eq(1)
  end

  it 'preserves the previous generation on rollback and reads Mongo when Redis is unavailable', :requires_transactions do
    current_rows
    expect do
      Reservation.with_session do |session|
        session.with_transaction { row.update!(title: 'Rolled back'); raise 'abort' }
      end
    end.to raise_error('abort')
    expect(current_rows.first.title).not_to eq('Rolled back')
    allow(store).to receive(:fetch).and_raise(Redis::CannotConnectError)
    row.reload.update!(title: 'While offline')
    expect(current_rows.first.title).to eq('While offline')
    allow(store).to receive(:fetch).and_call_original
    expect(current_rows.first.title).to eq('While offline')
    row.destroy!
    expect(current_rows).to be_empty
  end
end
