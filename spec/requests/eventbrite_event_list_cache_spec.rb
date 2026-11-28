require 'rails_helper'

RSpec.describe 'Redis-backed Eventbrite lists', type: :request do
  include ReservationReadMeasurement
  let(:cache) { EventbriteIntegration::EventListCache }
  let(:today) { Time.current.in_time_zone('America/New_York').to_date }

  before do
    allow(Service::MemberProvisioning).to receive(:invite_slack)
    allow(EventbriteIntegration::Configuration).to receive(:organization_ids).and_return(['space'])
    expect(EventbriteIntegration::Client).not_to receive(:new)
  end

  def event(id, **attrs)
    EventbriteEvent.create!({ organization_id: 'space', eventbrite_id: id, name: id,
      listed: true, status: 'live', starts_at: 1.day.from_now }.merge(attrs))
  end

  def event_reads(&request)
    measure_reservation_reads(&request)[:commands].select { |_, name| name.start_with?('eventbrite_') }
  end

  def public_ids(filters = {})
    get '/eventbrite/events.json', params: filters
    expect(response).to have_http_status(:ok)
    response.parsed_body.pluck('eventbrite_id')
  end

  def row_key(record)
    "#{cache.control}:#{REDIS.hget(cache.control, 'generation')}:row:#{record.id}"
  end

  it 'serves filtered, empty and far-future public lists without collection reads, with Mongo response parity' do
    event('ongoing', starts_at: 2.days.ago, ends_at: 1.hour.from_now)
    event('Wood [101]', tickets_remaining: 0)
    event('Wood advanced', starts_at: 90.days.from_now, tickets_remaining: 2)
    event('hidden', restricted: true)
    event('other org', organization_id: 'other')
    cache.rebuild!
    [{}, { name: '[101]', min_tickets_remaining: '0' }, { max_days: '120', notname: 'ongoing' },
     { name: 'missing' }].each do |filters|
      expect(event_reads { public_ids(filters) }).to be_empty
      warm = response.parsed_body
      allow(cache).to receive(:fetch).and_return(nil)
      public_ids(filters)
      expect(response.parsed_body).to eq(warm)
      allow(cache).to receive(:fetch).and_call_original
    end
    expect(public_ids).to eq(['ongoing', 'Wood [101]'])
    %w[html xml].each do |format|
      expect(event_reads { get "/eventbrite/events.#{format}" }).to be_empty
      expect(response).to have_http_status(:ok)
    end
  end

  it 'updates absolute expiry, hides private records, and removes destroyed events without rebuilding' do
    record = event('Workshop', tickets_remaining: 1)
    expect(public_ids).to eq(['Workshop'])
    key = row_key(record)
    expect(REDIS.call('PEXPIRETIME', key)).to eq((record.starts_at.to_r * 1000).floor + 86_400_000)
    record.update!(starts_at: 2.days.from_now, ends_at: 3.days.from_now)
    expect(REDIS.call('PEXPIRETIME', key)).to eq((record.ends_at.to_r * 1000).floor + 86_400_000)
    record.update!(restricted: true)
    expect(event_reads { expect(public_ids).to be_empty }).to be_empty
    record.destroy!
    expect(REDIS.exists?(key)).to be(false)
  end

  it 'repairs a lost payload or index and distinguishes a complete empty result from Redis loss' do
    record = event('Workshop')
    expect(public_ids).to eq(['Workshop'])
    REDIS.del(row_key(record))
    expect(public_ids).to eq(['Workshop'])
    group = EventbriteIntegration::EventListIndex.group('space')
    REDIS.del("#{cache.control}:#{REDIS.hget(cache.control, 'generation')}:public:#{group}")
    expect(public_ids).to eq(['Workshop'])
    expect(event_reads { expect(public_ids).to eq(['Workshop']) }).to be_empty
    allow(REDIS).to receive(:hmget).and_raise(Redis::CannotConnectError)
    expect(event_reads { expect(public_ids).to eq(['Workshop']) }).not_to be_empty
  end

  it 'only loads payloads in the requested range, then repairs a longer range on demand' do
    event('Nearby')
    later = event('Later', starts_at: 90.days.from_now)
    cache.rebuild!
    REDIS.del(row_key(later))
    expect(event_reads { expect(public_ids).to eq(['Nearby']) }).to be_empty
    expect(event_reads { expect(public_ids(max_days: '120')).to eq(%w[Nearby Later]) }).not_to be_empty
    expect(event_reads { expect(public_ids(max_days: '120')).to eq(%w[Nearby Later]) }).to be_empty
  end

  it 'uses Mongo during a pending write and rejects a staged rebuild overtaken by a privacy change' do
    record = event('Workshop')
    cache.rebuild!
    cache.with_change(record.id) do
      EventbriteEvent.where(id: record.id).update_all(restricted: true)
      expect(event_reads { expect(public_ids).to be_empty }).not_to be_empty
    end
    record.reload.update!(restricted: false)
    raced = false
    allow(REDIS).to receive(:pipelined).and_wrap_original do |method, &fill|
      result = method.call(&fill)
      unless raced
        raced = true
        record.update!(restricted: true)
      end
      result
    end
    expect { cache.rebuild! }.to raise_error(EventbriteIntegration::EventListCache::Changed)
    expect(event_reads { expect(public_ids).to be_empty }).to be_empty
  end

  it 'does not commit a privacy change if its pending marker cannot be written' do
    record = event('Workshop')
    cache.rebuild!
    allow(REDIS).to receive(:hset).and_call_original
    allow(REDIS).to receive(:hset).with(cache.control, 'revision', anything, 'pending', anything).and_raise(Redis::CannotConnectError)
    expect { record.update!(restricted: true) }.to raise_error(Redis::CannotConnectError)
    expect(record.reload.restricted).to be(false)
    expect(public_ids).to eq(['Workshop'])
  end

  it 'recovers from a publication failure after Mongo has committed a visibility change' do
    record = event('Workshop')
    cache.rebuild!
    allow_any_instance_of(EventbriteIntegration::EventListIndex).to receive(:store).and_wrap_original do |method, *args, **opts|
      raise Redis::CannotConnectError if opts[:pending]
      method.call(*args, **opts)
    end
    expect { record.update!(restricted: true) }.to raise_error(Redis::CannotConnectError)
    expect(record.reload.restricted).to be(true)
    expect(event_reads { expect(public_ids).to be_empty }).not_to be_empty
    expect(event_reads { expect(public_ids).to be_empty }).to be_empty
  end

  it 'keeps a finished event on the warm staff list for its Eastern start date and prunes it afterwards' do
    travel_to(Time.current.tomorrow.in_time_zone('America/New_York').change(hour: 12)) do
      ended = event('Morning', starts_at: 2.hours.ago, ends_at: 1.hour.ago, invalidated_at: Time.current)
      event('Later', starts_at: 10.days.from_now)
      staff = create(:member, role: 'admin')
      sign_in staff
      cache.rebuild!
      index_key = row_key(ended).split(':row:').first
      path = '/api/admin/eventbrite/events'
      expect(event_reads { get path, params: { from_date: today.iso8601, to_date: today.iso8601 } }).to be_empty
      expect(response.parsed_body.pluck('name')).to eq(['Morning'])
      expect(public_ids).to eq(['Later'])
      travel 3.days
      sign_out staff
      sign_in staff
      expect(event_reads { get path, params: { from_date: Date.current.tomorrow.iso8601 } }).to be_empty
      expect(response).to have_http_status(:ok)
      expect(response.parsed_body.pluck('name')).to eq(['Later'])
      expect(REDIS.hexists(index_key, ended.id.to_s)).to be(false)
    end
  end

  it 'serves authorized staff pages, including private events, with the same totals, filters and order as Mongo' do
    sign_in create(:member, role: 'resource_manager')
    52.times { |i| event("Wood #{i}", listed: false, restricted: true, status: 'draft') }
    event('Wood Open House', status: 'draft')
    event('Wood other org', organization_id: 'other', status: 'draft')
    filters = { from_date: today.iso8601, search: 'WOOD', status: 'draft', exclude_open_house: 'true', pageNum: 1 }
    cache.rebuild!
    path = '/api/admin/eventbrite/events'
    expect(event_reads { get path, params: filters }).to be_empty
    expect(response).to have_http_status(:ok)
    expect(response.headers['total-items'].to_i).to eq(52)
    rows = response.parsed_body
    expect(rows.size).to eq(2)
    expect(event_reads { get path, params: filters.merge(search: 'absent') }).to be_empty
    expect(response.parsed_body).to eq([])
    allow(cache).to receive(:fetch).and_return(nil)
    get path, params: filters
    expect(response.parsed_body).to eq(rows)
    expect(event_reads { get path, params: { from_date: today.yesterday.iso8601 } }).not_to be_empty
    get path, params: filters.merge(organization_id: 'other')
    expect(response).to have_http_status(:forbidden)
  end

  it 'uses Mongo for the last hour of a 25-hour staff day if early event keys can have expired' do
    travel_to(Time.utc(2027, 11, 8, 4, 45)) do
      event('Early Sunday', starts_at: Time.utc(2027, 11, 7, 4, 5), ends_at: Time.utc(2027, 11, 7, 4, 15))
      sign_in create(:member, role: 'admin')
      get '/api/admin/eventbrite/events', params: { from_date: '2027-11-07' }
      expect(response.parsed_body.pluck('name')).to eq(['Early Sunday'])
      expect(public_ids).to be_empty
    end
  end

  it 'keeps staff details on Mongo and checks staff privileges even with a warm list' do
    record = event('Private', listed: false)
    EventbriteTicketClass.create!(organization_id: 'space', eventbrite_id: 'ticket', event_id: 'Private')
    cache.rebuild!
    staff = create(:member, role: 'resource_manager')
    sign_in staff
    path = '/api/admin/eventbrite/events'
    expect(event_reads { get path, params: { from_date: today.iso8601 } }).to be_empty
    expect(response.headers['Cache-Control'].to_s.split(/,\s*/)).not_to include('public')
    reads = event_reads { get "#{path}/#{record.id}" }
    expect(reads.map(&:last)).to include('eventbrite_events', 'eventbrite_ticket_classes')
    expect(response.parsed_body.fetch('ticketClasses').pluck('eventbriteId')).to eq(['ticket'])
    sign_out staff
    sign_in create(:member)
    get path, params: { from_date: today.iso8601 }
    expect(response).to have_http_status(:forbidden)
  end
end
