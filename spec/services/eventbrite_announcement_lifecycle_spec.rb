require 'rails_helper'

RSpec.describe 'Eventbrite announcement lifecycle' do
  let(:client) { instance_double(EventbriteIntegration::Client) }
  let(:service) { EventbriteIntegration::Announcements.new(client) }
  let(:inventory) { [{ 'id' => 'ticket', 'quantity_total' => 10, 'quantity_sold' => 3 }] }
  let(:payloads) do
    %w[series first second].each_with_index.to_h do |id, index|
      [id, { 'id' => id, 'organization_id' => 'org', 'name' => { 'text' => 'Series' },
        'listed' => true, 'status' => 'live', 'is_series_parent' => id == 'series',
        'series_id' => 'series', 'is_series' => true, 'capacity' => 10,
        'start' => { 'utc' => (index + 1).days.from_now.iso8601, 'timezone' => 'America/New_York' },
        'url' => "https://example.com/#{id}" }]
    end
  end
  before do
    allow(EventbriteIntegration::Configuration).to receive(:organization_ids).and_return(['org'])
    allow(client).to receive(:get) { |path, _| payloads.fetch(path.split('/')[1]) }
    allow(client).to receive(:each_page) do |path, *_, &block|
      body = if path.start_with?('series/', 'organizations/')
        { 'events' => [payloads['second'], payloads['first']] }
      else
        { 'ticket_classes' => inventory }
      end
      block.call(body, nil)
    end
  end

  it 'announces the earliest occurrence once even when the later webhook arrives first' do
    service.webhook({ 'type' => 'event', 'id' => 'second' }, 'event.published')
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    expect(EventbriteSlackDelivery.count).to eq(1)
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['first'])
    expect(EventbriteEvent.where(eventbrite_id: 'first').first.series_parent).to be(false)
    expect(EventbriteEvent.where(eventbrite_id: 'first').first.tickets_remaining).to eq(7)
  end

  it 'selects an unmarked date for publication and upcoming reminders even when the parent is silent' do
    %w[first series].each { |id| payloads[id]['venue'] = { 'name' => 'Silent Reminder' } }
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published')
    expect(EventbriteSlackDelivery.where(kind: 'publication').sole.event_ids).to eq(['second'])
    expect(service.upcoming(7).sole.event_ids).to eq(['second'])
    payloads['second']['venue'] = { 'name' => 'silent reminder' }
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published', received_at: Time.current)
    expect(service.upcoming(7)).to be_empty
  end

  it 'retries a fresh series publication until occurrences become visible' do
    allow(client).to receive(:each_page).with('series/series/events/', anything).and_yield({ 'events' => [] }, nil)
    expect { service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published', received_at: Time.current) }
      .to raise_error(EventbriteIntegration::Client::Deferred)
    expect(EventbriteSlackDelivery.count).to eq(0)
    allow(client).to receive(:each_page).with('series/series/events/', anything).and_yield({ 'events' => [payloads['first']] }, nil)
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published', received_at: 1.minute.ago)
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['first'])
  end

  it 'posts once across repeated published webhook jobs and repeated outbox execution' do
    slack = double('Slack', chat_postMessage: { 'ts' => '123.456', 'channel' => 'CTEST' }, chat_update: { 'ok' => true })
    allow(Service::SlackConnector).to receive(:client).and_return(slack)
    allow(Service::SlackConnector).to receive(:resolved_channel_id).and_return('CTEST')
    allow(EventbriteIntegration::Client).to receive(:new).and_return(client)
    %w[second first first].each do |id|
      inbox = EventbriteWebhookDelivery.create!(resource: { 'type' => 'event', 'id' => id }, action: 'event.published')
      EventbriteDeliveryJob.perform_now(inbox.id.to_s)
      expect(inbox.reload.completed_at).to be_present
      EventbriteSlackDeliveryJob.perform_now(EventbriteSlackDelivery.first.id.to_s)
    end
    EventbriteSlackDeliveryJob.perform_now(EventbriteSlackDelivery.first.id.to_s)
    expect(slack).to have_received(:chat_postMessage).once
    expect(EventbriteSlackDelivery.count).to eq(1)
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['first'])
    expect(EventbriteEvent.where(eventbrite_id: 'first').first.slack_receipts.values.map { |receipt| receipt['ts'] }).to eq(['123.456'])
  end

  it 'refreshes every saved message for order changes and schedules reconciliation' do
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    event = EventbriteEvent.where(eventbrite_id: 'first').first
    reminder = service.request(event, 'reminder', %w[first second], day: '2026-11-15')
    EventbriteOrder.create!(organization_id: 'org', eventbrite_id: 'order', event_id: 'first')
    versions = EventbriteSlackDelivery.all.to_h { |delivery| [delivery.id, delivery.revision] }
    inventory.first['quantity_sold'] = 1
    service.webhook({ 'type' => 'order', 'id' => 'order' }, 'order.refunded')
    EventbriteSlackDelivery.all.each { |delivery| expect(delivery.revision).to be > versions.fetch(delivery.id) }
    expect(event.reload.inventory_refresh_at).to be_within(3.seconds).of(5.minutes.from_now)
    expect(reminder.reload.event_ids).to eq(%w[first second])
    expect(event.tickets_sold).to eq(1)
    expect(event.tickets_remaining).to eq(9)
  end

  { 'order.placed' => 5, 'order.updated' => 4, 'order.refunded' => 1 }.each do |action, sold|
    it "edits the original and every historical reminder with current inventory on #{action}" do
      service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
      event = EventbriteEvent.where(eventbrite_id: 'first').first
      service.request(event, 'reminder', ['first'], day: '2026-11-14')
      service.request(event, 'reminder', ['first'], day: '2026-11-15')
      messages = EventbriteSlackDelivery.all.to_a
      messages.each_with_index { |message, i| message.set(ts: "123.#{i}", channel: 'CTEST', due_at: nil) }
      slack = double('Slack', chat_update: { 'ok' => true })
      allow(Service::SlackConnector).to receive(:client).and_return(slack)
      allow(EventbriteIntegration::Client).to receive(:new).and_return(client)
      allow(client).to receive(:get).with('orders/order/', anything).and_return(
        { 'id' => 'order', 'event_id' => 'first', 'status' => action == 'order.refunded' ? 'refunded' : 'placed' })
      inventory.first['quantity_sold'] = sold
      inbox = EventbriteWebhookDelivery.create!(resource: { 'type' => 'order', 'id' => 'order' }, action: action)
      EventbriteDeliveryJob.perform_now(inbox.id.to_s)
      expect(inbox.reload.completed_at).to be_present
      messages.each { |message| EventbriteSlackDeliveryJob.perform_now(message.id.to_s) }
      expect(slack).to have_received(:chat_update).exactly(3).times
      messages.each do |message|
        expect(slack).to have_received(:chat_update).with(hash_including(ts: message.ts, text: include("#{sold} sold · #{10 - sold} remaining")))
      end
    end
  end

  it 'retains previous totals after a partial inventory fetch fails' do
    event = service.hydrate('first')
    opening = 1.day.from_now.change(usec: 0)
    event.update!(tickets_sold: 2, tickets_remaining: 8, ticket_sales_start_at: opening, has_member_ticket_class: true)
    allow(client).to receive(:each_page) do |_, *_, &block|
      block.call({ 'ticket_classes' => [{ 'id' => 'partial', 'quantity_sold' => 8, 'quantity_total' => 10 }] }, 'next')
      raise EventbriteIntegration::Client::ApiError.new(503, 'UNAVAILABLE')
    end
    expect { service.refresh(event) }.to raise_error(EventbriteIntegration::Client::ApiError)
    expect(event.reload.tickets_sold).to eq(2)
    expect(event.tickets_remaining).to eq(8)
    expect(event.ticket_sales_start_at).to eq(opening)
    expect(event.has_member_ticket_class).to be(true)
  end

  it 'includes ticket sale timing and member discount links in publication and reminder edits' do
    allow(ENV).to receive(:[]).and_call_original
    allow(ENV).to receive(:[]).with('EVENTBRITE_MEMBER_DISCOUNT_CODE').and_return('MEMBERS')
    opening = 1.hour.from_now.change(usec: 0)
    inventory.first.merge!('sales_start' => opening.iso8601, 'description' => 'Special MEMBER pricing')
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    event = EventbriteEvent.find_by(eventbrite_id: 'first')
    expect(event.ticket_sales_start_at).to eq(opening)
    expect(event.has_member_ticket_class).to be(true)
    reminder = service.request(event, 'reminder', ['first'], day: Time.current.in_time_zone('America/New_York').to_date.iso8601)
    slack = double('Slack', chat_postMessage: { 'ts' => '123.456', 'channel' => 'CTEST' }, chat_update: { 'ok' => true })
    allow(Service::SlackConnector).to receive(:client).and_return(slack)
    allow(Service::SlackConnector).to receive(:resolved_channel_id).and_return('CTEST')
    messages = EventbriteSlackDelivery.all.to_a
    messages.each { |message| EventbriteSlackDeliveryJob.perform_now(message.id.to_s) }
    expect(slack).to have_received(:chat_postMessage).with(hash_including(text: include('Tickets go on sale'), blocks: include(
      hash_including(type: 'actions', elements: include(hash_including(url: 'https://example.com/first?discount=MEMBERS')))
    ))).twice

    inventory.first.merge!('sales_start' => 1.hour.ago.iso8601, 'description' => 'General admission', 'quantity_sold' => 4)
    service.refresh(event)
    messages.each { |message| EventbriteSlackDeliveryJob.perform_now(message.id.to_s) }
    expect(slack).to have_received(:chat_update).with(hash_including(text: include('4 sold · 6 remaining'), blocks: include(
      hash_including(type: 'actions', elements: include(hash_including(url: 'https://example.com/first')))
    ))).twice
    expect(event.reload.ticket_sales_start_at).to be_nil
    expect(event.has_member_ticket_class).to be(false)
    expect(reminder.reload.ts).to be_present
  end

  it 'updates unpublished state without allocating a new publication' do
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    payloads['first']['status'] = 'draft'
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.unpublished')
    expect(EventbriteSlackDelivery.count).to eq(1)
    expect(EventbriteEvent.where(eventbrite_id: 'first').first.announcement_public?).to be(false)
  end

  it 'updates saved messages on unpublish even when inventory is inaccessible' do
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    delivery = EventbriteSlackDelivery.first
    delivery.set(ts: '123.456', channel: 'CTEST', due_at: nil, delivered_revision: delivery.revision)
    payloads['first']['status'] = 'draft'
    expect(client).not_to receive(:each_page).with('events/first/ticket_classes/')
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.unpublished')
    expect(delivery.reload.due_at).to be_present
    expect(delivery.revision).to be > delivery.delivered_revision
  end

  it 'unpublishes the whole series without requiring its occurrence listing' do
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    delivery = EventbriteSlackDelivery.first
    delivery.set(ts: '123.456', channel: 'CTEST', due_at: nil)
    payloads['series']['status'] = 'draft'
    expect(client).not_to receive(:each_page)
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.unpublished')
    expect(delivery.reload.due_at).to be_present
  end

  it 'removes only the unpublished date action, then all actions when the series is unpublished' do
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    event = EventbriteEvent.where(eventbrite_id: 'first').first
    reminder = service.request(event, 'reminder', %w[first second], day: '2026-11-15')
    reminder.set(ts: '123.456', channel: 'CTEST', due_at: nil)
    sent = []
    slack = double('Slack')
    allow(Service::SlackConnector).to receive(:client).and_return(slack)
    allow(slack).to receive(:chat_update) { |payload| sent << payload; { 'ok' => true } }
    payloads['first']['status'] = 'draft'
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.unpublished')
    EventbriteSlackDeliveryJob.perform_now(reminder.id.to_s)
    actions = sent.last[:blocks].select { |block| block[:type] == 'actions' }
    expect(actions.flat_map { |block| block[:elements].map { |item| item[:url] } }).to eq(['https://example.com/second'])
    payloads['series']['status'] = 'draft'
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.unpublished')
    EventbriteSlackDeliveryJob.perform_now(reminder.id.to_s)
    expect(sent.last[:blocks].none? { |block| block[:type] == 'actions' }).to be(true)
    expect(sent.last[:text].scan('No longer published').size).to eq(2)
  end

  it 'does not let historical occurrences block a new series announcement' do
    payloads['past'] = payloads['first'].deep_dup.merge('id' => 'past', 'start' => { 'utc' => 1.year.ago.iso8601 })
    allow(client).to receive(:each_page).with('series/series/events/', anything).and_yield({ 'events' => [payloads['past'], payloads['second'], payloads['first']] }, nil)
    expect(client).not_to receive(:each_page).with('events/past/ticket_classes/')
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published')
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['first'])
  end

  it 'chooses the next date when the first listed occurrence is now canceled' do
    allow(client).to receive(:get).with('events/first/', anything).and_return(payloads['first'].merge('status' => 'canceled'))
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published')
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['second'])
  end

  it 'reorders a rescheduled first occurrence before creating the series announcement' do
    allow(client).to receive(:get).with('events/first/', anything).and_return(payloads['first'].merge('start' => { 'utc' => 10.days.from_now.iso8601 }))
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published')
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['second'])
  end

  it 'retains an initial announcement after full hydration even if inventory fails' do
    allow(client).to receive(:each_page).with('events/first/ticket_classes/').and_raise(EventbriteIntegration::Client::ApiError.new(503, 'UNAVAILABLE'))
    expect { service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published') }.to raise_error(EventbriteIntegration::Client::ApiError)
    expect(EventbriteSlackDelivery.first.event_ids).to eq(['first'])
    expect(EventbriteSlackDelivery.first.due_at).to be_present
  end

  it 'keeps full venue and image details when a duplicate publish lists the series again' do
    allow(client).to receive(:get).with('events/first/', anything).and_return(payloads['first'].merge(
      'venue' => { 'name' => 'Workshop' }, 'logo' => { 'url' => 'https://example.com/image.png' }))
    service.webhook({ 'type' => 'event', 'id' => 'first' }, 'event.published')
    service.webhook({ 'type' => 'event', 'id' => 'second' }, 'event.published')
    event = EventbriteEvent.where(eventbrite_id: 'first').first
    expect(event.venue_label).to eq('Workshop')
    expect(event.image_url).to eq('https://example.com/image.png')
  end

  it 'uses an exclusive rolling cutoff and expands the same daily series reminder' do
    travel_to(Time.utc(2026, 11, 1, 5)) do
      first_run = service.upcoming('3')
      expect(first_run.size).to eq(1)
      expect(first_run.first.event_ids).to eq(['first'])
      wider = service.upcoming('4')
      expect(wider.first.id).to eq(first_run.first.id)
      expect(wider.first.event_ids).to match_array(%w[first second])
      expect(service.upcoming('1')).to eq([])
    end
  end

  it 'does not announce unlisted or restricted events' do
    payloads['first']['listed'] = false
    payloads['second']['invite_only'] = true
    service.webhook({ 'type' => 'event', 'id' => 'series' }, 'event.published')
    expect(EventbriteSlackDelivery.count).to eq(0)
  end

  it 'rechecks the reminder cutoff after fetching current event details' do
    travel_to(Time.utc(2026, 11, 1, 5)) do
      allow(client).to receive(:get).with('events/first/', anything).and_return(payloads['first'].merge('start' => { 'utc' => 10.days.from_now.iso8601 }))
      expect(service.upcoming('3')).to eq([])
    end
  end
end
