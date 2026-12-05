require 'rails_helper'

RSpec.describe EventsCalendar::Browser do
  let(:calendar) { 'only@example.test' }
  let(:actor) { create(:member, role: 'resource_manager') }
  let(:browser) { described_class.new(actor) }
  let(:start) { Time.utc(2027, 4, 13, 18) }
  before do
    allow(GoogleEvent).to receive(:calendar_id).and_return(calendar)
    allow(Service::MemberProvisioning).to receive(:invite_slack)
  end

  def google(id, **attrs)
    GoogleEvent.create!({ calendar_id: calendar, google_event_id: id, status: 'confirmed',
      visibility: 'default', starts_at: start, ends_at: start + 1.hour, name: 'Studio class' }.merge(attrs))
  end

  it 'deduplicates before pagination and filters the selected provider representation' do
    eb = EventbriteEvent.create!(organization_id: 'org', eventbrite_id: '16', name: 'Provider title',
      starts_at: start, ends_at: start + 1.hour)
    linked = google('matched', eventbrite_event_id: eb.id, creator_id: actor.id)
    50.times { |i| google("date#{i}", starts_at: start + (i + 1).hours) }
    expect(browser.list({}).then { |rows, count| [rows.size, count, rows.first['sources']] }).to eq([50, 51, %w[Eventbrite Google]])
    expect(browser.list(pageNum: 1).first.size).to eq(1)
    expect(browser.list(google: 'false').first.first).to include('sources' => ['Eventbrite'], 'name' => 'Provider title')
    expect(browser.list(eventbrite: 'false').first.first).to include('id' => linked.id.to_s, 'sources' => ['Google'])
    expect(browser.list(eventbrite: 'false', google: 'false')).to eq([[], 0])
    expect(browser.list(search: 'Provider').last).to eq(1)
    expect(browser.list(search: 'Provider', eventbrite: 'false').last).to eq(0)
    expect(browser.detail('Eventbrite', eb.id, true)).to include('creatorName' => actor.fullname, 'editId' => linked.id.to_s)
  end

  it 'suppresses marked occurrences and their counterparts before paging in every source view' do
    marked = EventbriteEvent.create!(organization_id: 'org', eventbrite_id: 'quiet', venue_label: 'silent reminder')
    other = EventbriteEvent.create!(organization_id: 'org', eventbrite_id: 'linked', venue_label: 'Studio')
    copies = [google('a', eventbrite_event_id: marked.id),
      google('b', eventbrite_event_id: other.id, venue_label: '  Silent Reminder  ')]
    51.times { |i| google("visible#{i}", venue_label: 'Silent Reminder Room') }
    expect(browser.list({}).then { |rows, count| [rows.size, count] }).to eq([50, 51])
    expect(browser.list(pageNum: 1).first.size).to eq(1)
    expect(browser.list(eventbrite: 'false').last).to eq(51)
    expect(browser.list(google: 'false')).to eq([[], 0])
    [marked, other].each { |event| expect(browser.detail('Eventbrite', event.id, true)).to be_nil }
    copies.each { |event| expect(browser.detail('Google', event.id, false)).to be_nil }
  end

  it 'hides other drafts, compares half-open intervals and expands only the relevant shop blackouts' do
    shop = Shop.create!(name: 'Metal Shop')
    other = Shop.create!(name: 'Wood Shop')
    row = google('myhold', creator_id: actor.id, portal_state: 'draft', shop_id: shop.id)
    google('otherhold', creator_id: BSON::ObjectId.new, portal_state: 'draft', name: 'Hidden title')
    google('same', venue_label: 'Upstairs: METAL-shop room')
    google('wrong', venue_label: 'metal shopping')
    google('adjacent', starts_at: row.ends_at, venue_label: 'Metal shop')
    Reservation.collection.insert_many([shop, other].map { |s| { shop_id: s.id, status: 'approved',
      title: s.name, start_at: start, end_at: start + 1.hour } })
    ReservationBlackout.collection.insert_one(shop_id: shop.id, recurrence: 'weekly', weekday: 2,
      start_time: '14:00', end_time: '15:00', title: 'Maintenance')
    expect(browser.list({}).first.map { |e| e['name'] }).not_to include('Hidden title')
    conflicts = EventsCalendar::Advisories.for(row)
    expect(conflicts.map { |c| c[:source] }.tally).to eq('Google' => 2, 'Blackout' => 1, 'Reservation' => 1)
    expect(conflicts.map { |c| c[:name] }).to include('Private event hold', 'Metal Shop', 'Maintenance')
    expect(conflicts.to_json).not_to include('Hidden title', 'Wood Shop')
  end

  it 'updates an earlier Slack receipt for content edits and a move beyond the reminder window' do
    reminders = EventsCalendar::Reminders
    slack = double(chat_postMessage: { 'ts' => '1.2', 'channel' => 'CTEST' }, chat_update: { 'ok' => true })
    allow(Service::SlackConnector).to receive(:client).and_return(slack)
    allow(Service::SlackConnector).to receive(:resolved_channel_id).and_return('CTEST')
    event = google('studio', timezone: 'America/New_York')
    SystemConfig.set(EventsCalendar::Sync.snapshot_key(calendar), start.iso8601)
    posted = travel_to(start - 2.days) do
      reminders.upcoming(3).sole.tap { |receipt| EventbriteSlackDeliveryJob.perform_now(receipt.id) }
    end

    travel_to(start - 1.day) do
      event.update!(name: 'Turning class', venue_label: 'Wood shop')
      expect(reminders.upcoming(3)).to include(posted)
      expect(slack).to receive(:chat_update).with(hash_including(ts: '1.2', channel: 'CTEST', text: /Turning class/)) do |message|
        expect(message[:blocks].first.dig(:text, :text)).to include('Wood shop')
      end
      EventbriteSlackDeliveryJob.perform_now(posted.id)

      event.update!(starts_at: start + 7.days, ends_at: start + 7.days + 1.hour)
      expect(reminders.upcoming(3)).to contain_exactly(posted)
      expect(slack).to receive(:chat_update).with(hash_including(ts: '1.2', channel: 'CTEST')) do |message|
        expect(message[:blocks].first.dig(:text, :text)).to include('Apr 20')
      end
      EventbriteSlackDeliveryJob.perform_now(posted.id)
      expect(reminders.upcoming(3)).to be_empty
      expect(slack).to have_received(:chat_postMessage).once
    end
  end

  it 'uses the last complete snapshot, groups dates, and retires a delivered reminder after a late link' do
    travel_to(start - 1.hour) do
      first = google('first', series_id: 'series')
      second = google('second', series_id: 'series', visibility: 'public')
      google('silent', series_id: 'series', venue_label: '  SILENT REMINDER ')
      %w[private confidential].each { |v| google(v, visibility: v) }
      google('tentative', status: 'tentative')
      google('pending', privacy_pending: true)
      expect(EventsCalendar::Reminders.upcoming(1)).to be_empty
      SystemConfig.set(EventsCalendar::Sync.snapshot_key(calendar), 1.day.ago.iso8601)
      client = instance_double(Google::Apis::CalendarV3::CalendarService)
      allow(Service::GoogleWorkspace).to receive(:calendar).and_return(client)
      allow(client).to receive(:list_events).and_raise('unavailable')
      expect { EventsCalendar::Sync.run }.to raise_error(/Last snapshot/)
      slack = double(chat_postMessage: { 'ts' => '1.2', 'channel' => 'CTEST' }, chat_update: { 'ok' => true })
      allow(Service::SlackConnector).to receive(:client).and_return(slack)
      allow(Service::SlackConnector).to receive(:resolved_channel_id).and_return('CTEST')
      delivery = EventsCalendar::Reminders.upcoming(1).sole
      expect(delivery.event_ids).to match_array(%w[first second])
      EventbriteSlackDeliveryJob.perform_now(delivery.id)
      expect(slack).to have_received(:chat_postMessage).once
      first.set(venue_label: 'silent reminder')
      EventbriteEvent.create!(organization_id: 'org', eventbrite_id: 'eb', status: 'live',
        starts_at: second.starts_at, ends_at: second.ends_at, name: 'Studio')
      expect(second.reload.eventbrite_event_id).to be_present
      EventsCalendar::Reminders.upcoming(1).each { |receipt| EventbriteSlackDeliveryJob.perform_now(receipt.id) }
      expect(slack).to have_received(:chat_update).with(hash_including(ts: '1.2', text: /withdrawn/))
      expect(slack).to have_received(:chat_postMessage).once
    end
  end
end
