require 'rails_helper'

RSpec.describe EventsCalendar::Sync do
  let(:calendar) { 'events@example.test' }
  let(:client) { instance_double(Google::Apis::CalendarV3::CalendarService) }
  let(:v3) { Google::Apis::CalendarV3 }
  let(:actor) { create(:member, role: 'resource_manager') }
  let(:inputs) { { request_id: SecureRandom.uuid, local_start: '2027-03-14T01:30', duration: 2 } }
  before do
    allow(GoogleEvent).to receive(:calendar_id).and_return(calendar)
    allow(Service::GoogleWorkspace).to receive(:calendar).and_return(client)
    allow(Service::MemberProvisioning).to receive(:invite_slack)
  end

  def occurrence(id, title = 'Welding class')
    v3::Event.new(id: id, etag: 'v1', summary: title, status: 'confirmed', visibility: 'public',
      start: v3::EventDateTime.new(date_time: '2027-03-14T06:30:00Z'.to_datetime),
      end: v3::EventDateTime.new(date_time: '2027-03-14T08:30:00Z'.to_datetime))
  end

  def page(*items, token: nil)
    v3::Events.new(items: items, time_zone: 'America/New_York', next_page_token: token)
  end

  it 'promotes all pages together, preserves the snapshot on a failed read and reconciles removals', :requires_transactions do
    all_day = v3::Event.new(id: 'all', status: 'confirmed', visibility: 'confidential',
      recurring_event_id: 'series', original_start_time: v3::EventDateTime.new(date: '2027-03-13'),
      start: v3::EventDateTime.new(date: '2027-03-14'), end: v3::EventDateTime.new(date: '2027-03-15'))
    expect(client).to receive(:list_events).with(calendar, hash_including(single_events: true, show_deleted: true, page_token: nil))
      .and_return(page(occurrence('one'), token: 'more'))
    expect(client).to receive(:list_events).with(calendar, hash_including(page_token: 'more')).and_return(page(all_day))
    described_class.run
    saved = GoogleEvent.current.where(google_event_id: 'all').first
    expect([saved.date_start, saved.date_end, saved.ends_at - saved.starts_at, saved.original_start]).to eq(['2027-03-14', '2027-03-15', 23.hours, '2027-03-13'])
    expect(saved).not_to be_announceable
    stamp = SystemConfig.get(described_class.snapshot_key(calendar))
    expect(client).to receive(:list_events).ordered.and_return(page(occurrence('one', 'Uncommitted'), token: 'broken'))
    expect(client).to receive(:list_events).ordered.and_raise('page unavailable')
    expect { described_class.run }.to raise_error(/page unavailable.*Last snapshot/)
    expect(SystemConfig.get(described_class.snapshot_key(calendar))).to eq(stamp)
    expect(GoogleEvent.current.where(google_event_id: 'one').first.name).to eq('Welding class')
    expect(client).to receive(:list_events).and_return(page(v3::Event.new(id: 'one', status: 'cancelled')))
    described_class.run
    expect(GoogleEvent.visible.count).to eq(0)
  end

  it 'rolls back a partly written refresh, then moves a recurring exception without losing its link', :requires_transactions do
    instance = occurrence('instance')
    instance.recurring_event_id = 'series'
    instance.original_start_time = instance.start
    allow(client).to receive(:list_events).and_return(page(instance))
    described_class.run
    saved = GoogleEvent.current.first
    parent = EventbriteEvent.create!(organization_id: 'org', eventbrite_id: 'class', status: 'live',
      name: 'class', starts_at: saved.starts_at, ends_at: saved.ends_at)
    expect(saved.reload.eventbrite_event_id).to eq(parent.id)
    old_start = saved.starts_at
    stamp = SystemConfig.get(described_class.snapshot_key(calendar))
    instance.start = v3::EventDateTime.new(date_time: (old_start + 1.day).to_datetime)
    instance.end = v3::EventDateTime.new(date_time: (old_start + 1.day + 1.hour).to_datetime)
    allow(SystemConfig).to receive(:set).and_call_original
    allow(SystemConfig).to receive(:set).with(described_class.snapshot_key(calendar), anything).and_raise(Mongo::Error.new('write failed'))
    expect { described_class.run }.to raise_error(/write failed/)
    expect(saved.reload.starts_at).to eq(old_start)
    expect(SystemConfig.get(described_class.snapshot_key(calendar))).to eq(stamp)
    allow(SystemConfig).to receive(:set).with(described_class.snapshot_key(calendar), anything).and_call_original
    described_class.run
    expect(saved.reload.starts_at).to eq(old_start + 1.day)
    expect(saved.eventbrite_event_id).to eq(parent.id)
    expect(saved.original_start).to eq(instance.original_start_time.date_time.to_s)
    expect(GoogleEvent.count).to eq(1)
    # Direct deletion bypasses Eventbrite model callbacks. Full sync still repairs privacy.
    allow(client).to receive(:list_events).and_return(page)
    EventbriteEvent.collection.find(_id: parent.id).delete_one
    expect(client).to receive(:get_event).with(calendar, instance.id).and_return(instance)
    expect(client).to receive(:patch_event).with(calendar, instance.id, anything, send_updates: 'none', options: { header: { 'If-Match' => 'v1' } })
    described_class.run
    expect(saved.reload.visibility).to eq('private')
  end

  it 'matches exact instants and whole words, ranks candidates and keeps a saved link across edits' do
    google = occurrence('one', 'Intro: WELDING – class')
    attrs = EventsCalendar::Provider.attributes(google, 'America/New_York')
    base = { organization_id: 'org', starts_at: attrs[:starts_at], ends_at: attrs[:ends_at], status: 'live' }
    %w[Weld Welding].each_with_index { |name, i| EventbriteEvent.create!(base.merge(eventbrite_id: i.to_s, name: name)) }
    EventbriteEvent.create!(base.merge(eventbrite_id: 'late', name: google.summary, ends_at: attrs[:ends_at] + 1.second))
    winner = EventbriteEvent.create!(base.merge(eventbrite_id: 'class', name: 'CLASS welding'))
    row = GoogleEvent.create!(attrs.merge(google_event_id: 'one', calendar_id: calendar))
    EventsCalendar::Matching.link(row)
    expect(row.reload.eventbrite_event_id).to eq(winner.id)
    winner.update!(name: 'Renamed', starts_at: 3.days.from_now)
    expect(row.reload.eventbrite_event_id).to eq(winner.id)
    allow(client).to receive(:get_event).and_return(google)
    expect(client).to receive(:patch_event).and_raise(Google::Apis::ServerError.new('Unavailable'))
    winner.update!(status: 'canceled')
    expect(row.reload).to be_privacy_pending
    expect(row).not_to be_announceable
    expect(client).to receive(:patch_event).with(calendar, 'one', anything, send_updates: 'none', options: { header: { 'If-Match' => 'v1' } })
    EventsCalendar::Matching.protect(row)
    expect(row.reload.visibility).to eq('private')
    expect(row).not_to be_privacy_pending
  end

  it 'rejects DST gaps, resolves repeated Eastern times and adds elapsed whole hours' do
    timing = EventsCalendar::Timing
    expect { timing.bounds(local_start: '2027-03-14T02:30', duration: 1) }.to raise_error(ArgumentError, /does not exist/)
    ambiguous = { local_start: '2027-11-07T01:30', duration: 1 }
    expect { timing.bounds(ambiguous) }.to raise_error(ArgumentError, /first or second/)
    first = timing.bounds(ambiguous.merge(utc_offset: -14_400))
    second = timing.bounds(ambiguous.merge(utc_offset: -18_000))
    expect(first[:ends_at]).to eq(second[:starts_at])
    expect { timing.bounds(inputs.merge(duration: 1.5)) }.to raise_error(ArgumentError, /whole-hour/)
  end

  describe 'portal holds', :requires_transactions do
    let(:workflow) { EventsCalendar::Drafts.new(actor, inputs) }
    let(:final) { inputs.merge(name: 'Welding class', summary: 'Learn to weld', venue_label: 'Welding shop') }
    before do
      @remote = nil
      allow(client).to receive(:insert_event) do |_, body, **|
        @remote ||= body.tap { |r| r.etag = 'v1' }
      end
      allow(client).to receive(:get_event) { @remote }
      allow(client).to receive(:patch_event) do |_, _, body, **|
        @remote = body.tap { |r| r.id = @remote.id; r.etag = 'v2' }
      end
    end

    it 'reuses the same hold, restricts ownership and completes a publish after a failed local audit' do
      row = workflow.create
      expect(workflow.create.id).to eq(row.id)
      expect(client).to have_received(:insert_event).once
      expect([@remote.status, @remote.visibility, @remote.transparency]).to eq(%w[tentative private opaque])
      expect(row.creator_id).to eq(actor.id)
      stranger = create(:member, role: 'admin')
      expect { EventsCalendar::Drafts.new(stranger, final).change(row, 'publish') }.to raise_error(Error::Forbidden)
      allow(Service::AuditLogger).to receive(:log).and_call_original
      allow(Service::AuditLogger).to receive(:log).with(hash_including(event_type: 'calendar_event_published')).and_return(nil)
      publish = EventsCalendar::Drafts.new(actor, final)
      expect { publish.change(row, 'publish') }.to raise_error(/audit/)
      expect(@remote.status).to eq('confirmed')
      expect(@remote.visibility).to eq('public')
      allow(Service::AuditLogger).to receive(:log).with(hash_including(event_type: 'calendar_event_published')).and_call_original
      expect(publish.change(row.reload, 'publish').portal_state).to eq('published')
      expect(client).to have_received(:patch_event).once
      expect(GoogleEvent.count).to eq(1)
      expect(AuditLog.where(event_type: 'calendar_event_published').count).to eq(1)
      expect { EventsCalendar::Drafts.new(stranger, final.merge(etag: 'stale')).change(row, 'delete') }.to raise_error(EventsCalendar::Conflict)
    end

    it 'allows only the creator or an admin to edit a published portal event, and surfaces provider errors' do
      row = EventsCalendar::Drafts.new(actor, final).change(workflow.create, 'publish')
      edits = final.merge(name: 'Evening class', etag: row.etag, visibility: 'confidential')
      board = create(:member, role: 'board_member')
      expect { EventsCalendar::Drafts.new(board, edits).change(row, 'edit') }.to raise_error(Error::Forbidden)
      admin = create(:member, role: 'admin')
      editor = EventsCalendar::Drafts.new(admin, edits)
      edited = editor.change(row, 'edit')
      expect([edited.name, edited.visibility, edited.creator_id]).to eq(['Evening class', 'confidential', actor.id])
      expect(client).to receive(:delete_event).and_raise(Google::Apis::ClientError.new('insufficient writer access', status_code: 403))
      expect { editor.change(edited, 'delete') }.to raise_error(/insufficient writer access/)
      expect(AuditLog.where(event_type: 'calendar_event_delete_failed', actor_id: admin.id).count).to eq(1)
      expect(client).to receive(:delete_event)
      editor.change(edited, 'delete')
      expect(GoogleEvent.count).to eq(0)
      expect(AuditLog.where(event_type: 'calendar_event_deleted', actor_id: admin.id).count).to eq(1)
    end

    it 'recovers a lost insert response on the same ID and retains a locally failed cancellation for retry' do
      allow(client).to receive(:insert_event) do |_, body, **|
        unless @remote
          @remote = body.tap { |r| r.etag = 'v1' }
          raise Google::Apis::ServerError.new('lost response')
        end
        raise Google::Apis::ClientError.new('already exists', status_code: 409)
      end
      expect { workflow.create }.to raise_error(Google::Apis::ServerError)
      expect(GoogleEvent.first.portal_state).to eq('creating')
      row = workflow.create
      expect(row.google_event_id).to eq(@remote.id)
      allow(client).to receive(:delete_event) { @remote = nil }
      allow(Service::AuditLogger).to receive(:log).and_return(nil)
      expect { workflow.change(row, 'cancel') }.to raise_error(/audit/)
      expect(row.reload.portal_state).to eq('cancelling')
      allow(Service::AuditLogger).to receive(:log).and_call_original
      workflow.change(row, 'cancel')
      expect(GoogleEvent.count).to eq(0)
      expect(client).to have_received(:delete_event).once
    end

    it 'cannot delete an occurrence Google confirmed after cleanup read its provisional version' do
      row = workflow.create
      row.set(created_at: 25.hours.ago)
      expect(client).to receive(:delete_event).with(calendar, row.google_event_id, send_updates: 'none', options: { header: { 'If-Match' => 'v1' } }) do
        @remote.status, @remote.visibility, @remote.etag = 'confirmed', 'public', 'v2'
        @remote.extended_properties.private['portalState'] = 'published'
        raise Google::Apis::ClientError.new('version changed', status_code: 412)
      end
      EventsCalendar::Drafts.cleanup
      EventsCalendar::Drafts.cleanup
      expect(row.reload.portal_state).to eq('published')
    end

    it 'keeps a remotely published hold during expiry, and retries a failed deletion' do
      row = workflow.create
      row.set(created_at: 25.hours.ago)
      expect(client).to receive(:delete_event).and_raise(Google::Apis::ServerError.new('unavailable'))
      EventsCalendar::Drafts.cleanup
      expect(row.reload.portal_state).to eq('cancelling')
      @remote.extended_properties.private['portalState'] = 'published'
      @remote.status = 'confirmed'
      @remote.visibility = 'public'
      EventsCalendar::Drafts.cleanup
      expect(row.reload.portal_state).to eq('published')
      expect(client).to have_received(:insert_event).once
    end
  end
end
