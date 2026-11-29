require 'rails_helper'
require 'rake'

RSpec.describe 'Eventbrite event list reconciliation' do
  let(:client) { EventbriteIntegration::Backfill::WaitingClient.allocate }
  let(:calls) { [] }
  let(:details) do
    %w[Nearby Later Private Historic].zip([1.hour.from_now, 90.days.from_now, 2.days.from_now, 10.days.ago]).to_h do |id, time|
      [id, { 'id' => id, 'organization_id' => 'space', 'name' => { 'text' => id },
        'start' => { 'utc' => time.utc.iso8601 }, 'status' => 'live', 'listed' => id != 'Private' }]
    end
  end
  let(:classes) { [{ 'id' => 'admission', 'inventory_tier_id' => 'pool', 'quantity_total' => 8, 'quantity_sold' => 1 }] }
  let(:pool) { { 'id' => 'pool', 'quantity_total' => 6, 'quantity_sold' => 1 } }
  let(:last_page) { { 'has_more_items' => false } }

  before do
    Rails.application.load_tasks unless Rake::Task.task_defined?('eventbrite:backfill_events')
    allow(EventbriteIntegration::Configuration).to receive(:validate!)
    allow(EventbriteIntegration::Configuration).to receive(:organization_ids).and_return(['space'])
    allow(EventbriteIntegration::Backfill::WaitingClient).to receive(:new).and_return(client)
    allow(client).to receive(:request_count) { calls.size }
    allow(client).to receive(:get) do |path, params = {}|
      calls << [path, params]
      case path
      when 'organizations/space/events/'
        { 'events' => details.values, 'pagination' => last_page }
      when %r{^events/\w+/ticket_classes/$}
        { 'ticket_classes' => classes, 'pagination' => last_page }
      when %r{^events/\w+/inventory_tiers/$}
        if params['continuation']
          { 'inventory_tiers' => [pool], 'pagination' => last_page }
        else
          { 'inventory_tiers' => [], 'pagination' => { 'has_more_items' => true, 'continuation' => 'next' } }
        end
      else
        details.fetch(path.split('/').fetch(1)).merge('summary' => 'Expanded description')
      end
    end
    expect(Service::SlackConnector).not_to receive(:client)
  end

  def invoke(name, *args)
    task = Rake::Task["eventbrite:#{name}"]
    task.reenable
    task.invoke(*args)
  end

  %w[backfill_events announce_upcoming].each do |command|
    it "refreshes the full current inventory once during #{command} and preserves the task's own scope" do
      allow(ENV).to receive(:[]).and_call_original
      allow(ENV).to receive(:[]).with('NAME_INCLUDE').and_return('Nearby')
      # Backfill snapshots its incoming options via ENV.to_h.
      allow(ENV).to receive(:to_h).and_return(ENV.to_hash.merge('NAME_INCLUDE' => 'Nearby'))
      allow(EventbriteSlackDeliveryJob).to receive(:perform_now) do |id|
        EventbriteSlackDelivery.find(id).set(due_at: nil, ts: '1.23')
      end
      invoke(command)
      %w[Nearby Later Private].each do |id|
        event = EventbriteEvent.find_by(eventbrite_id: id)
        expect(event.tickets_remaining).to eq(5)
        expect(event.summary).to eq('Expanded description')
        expect(calls.count { |path, _| path == "events/#{id}/ticket_classes/" }).to eq(1)
        expect(calls.count { |path, _| path == "events/#{id}/inventory_tiers/" }).to eq(2)
      end
      expect(calls.none? { |path, _| path.start_with?('events/Historic/') }).to be(true)
      expect(calls.count { |path, _| path == 'organizations/space/events/' }).to eq(1)
      expect(calls.first.last.fetch('time_filter')).to eq('all')
      expect(EventbriteIntegration::PublicEvents.list({ max_days: '120' }).pluck('eventbrite_id')).to eq(%w[Nearby Later])
      if command == 'backfill_events'
        expect(EventbriteSyncRun.first.processed).to eq(1)
        expect(EventbriteSlackDelivery.count).to eq(0)
      else
        expect(EventbriteSlackDelivery.all.pluck(:event_ids)).to eq([['Nearby']])
      end
    end
  end

  it 'keeps the prior inventory and generation when the second tier page fails' do
    event = EventbriteEvent.create!(organization_id: 'space', eventbrite_id: 'Nearby',
      starts_at: 1.hour.from_now, tickets_remaining: 9, name: 'Nearby', listed: true, status: 'live')
    cache = EventbriteIntegration::EventListCache
    cache.rebuild!
    original = REDIS.hget(cache.control, 'generation')
    allow(client).to receive(:get).with('events/Nearby/inventory_tiers/', { 'continuation' => 'next' })
      .and_raise(EventbriteIntegration::Client::ApiError.new(503, 'UNAVAILABLE'))
    expect { invoke('backfill_events') }.to raise_error(EventbriteIntegration::Client::ApiError)
    expect(event.reload.tickets_remaining).to eq(9)
    expect(REDIS.hget(cache.control, 'generation')).to eq(original)
    expect(EventbriteSyncRun.first.completed_at).to be_nil
    expect(EventbriteIntegration::PublicEvents.list({}).first.fetch('tickets_remaining')).to eq(9)
  end

  it 'leaves confirmed inventory in place if a successful response omits a referenced tier' do
    record = EventbriteEvent.create!(organization_id: 'space', eventbrite_id: 'Nearby',
      starts_at: 1.hour.from_now, tickets_sold: 3, tickets_remaining: 7)
    allow(client).to receive(:get).with('events/Nearby/inventory_tiers/', { 'continuation' => 'next' })
      .and_return({ 'inventory_tiers' => [], 'pagination' => last_page })
    expect { invoke('backfill_events') }.to raise_error(EventbriteIntegration::Client::ApiError, /INCOMPLETE_INVENTORY/)
    expect([record.reload.tickets_sold, record.tickets_remaining]).to eq([3, 7])
    expect(EventbriteSyncRun.first.completed_at).to be_nil
  end

  it 'discovers a finished occurrence from earlier today without announcing it' do
    travel_to(Time.current.tomorrow.in_time_zone('America/New_York').change(hour: 12)) do
      details['Morning'] = details.fetch('Nearby').merge('id' => 'Morning',
        'start' => { 'utc' => 3.hours.ago.utc.iso8601 }, 'end' => { 'utc' => 2.hours.ago.utc.iso8601 })
      allow(EventbriteSlackDeliveryJob).to receive(:perform_now) { |id| EventbriteSlackDelivery.find(id).set(due_at: nil, ts: '1.23') }
      invoke('announce_upcoming')
      expect(EventbriteEvent.find_by(eventbrite_id: 'Morning').tickets_remaining).to eq(5)
      expect(EventbriteSlackDelivery.all.pluck(:event_ids)).to eq([['Nearby']])
    end
  end

  it 'sends windowed reminders even if inventory fails later for a distant occurrence' do
    expect(EventbriteSlackDeliveryJob).to receive(:perform_now).once { |id| EventbriteSlackDelivery.find(id).set(due_at: nil, ts: '1.23') }
    allow(client).to receive(:get).with('events/Later/ticket_classes/', {})
      .and_raise(EventbriteIntegration::Client::ApiError.new(503, 'UNAVAILABLE'))
    expect { invoke('announce_upcoming') }.to raise_error(EventbriteIntegration::Client::ApiError)
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['Nearby'])
    expect(EventbriteSlackDelivery.first.ts).to eq('1.23')
  end

  it 'uses each organization page once while reconciling a resumed backfill' do
    run = EventbriteSyncRun.create!(kind: 'events', organizations: ['space'], filters: {},
      progress: { 'space' => { 'cursor' => 'next' } })
    pages = []
    allow(client).to receive(:get).with('organizations/space/events/', anything) do |_, params|
      cursor = params['continuation']
      pages << cursor
      cursor ? { 'events' => [details.fetch('Later')], 'pagination' => last_page } :
        { 'events' => [details.fetch('Nearby')], 'pagination' => { 'has_more_items' => true, 'continuation' => 'next' } }
    end
    EventbriteIntegration::Backfill.new('events', { 'RESUME_RUN_ID' => run.id.to_s }).call(reconcile_lists: true)
    expect(pages).to eq([nil, 'next'])
    expect(run.reload.processed).to eq(1)
    expect(EventbriteEvent.all.pluck(:tickets_remaining)).to eq([5, 5])
  end

  it 'retains a concurrent webhook privacy edit when a slower unversioned provider response arrives' do
    travel_to(Time.current) do
      cache = EventbriteIntegration::EventListCache
      cache.rebuild!
      allow(client).to receive(:get).with('events/Nearby/', anything) do
        old = details.fetch('Nearby')
        travel 2.seconds
        EventbriteIntegration::Synchronizer.new(client).import_event(old.merge('invite_only' => true))
        old
      end
      invoke('backfill_events')
      expect(EventbriteEvent.find_by(eventbrite_id: 'Nearby').restricted).to be(true)
      expect(EventbriteIntegration::PublicEvents.list({}).pluck('eventbrite_id')).not_to include('Nearby')
    end
  end
end
