require 'rails_helper'

RSpec.describe 'Shared volunteer display cache', type: :request do
  include ReservationReadMeasurement

  let(:station_token) { 'a' * 64 }
  let(:member) { create(:member, :current, firstname: 'Casey', lastname: 'Example') }
  let(:view) { { view: 'welcomepi' } }

  def cached(feed)
    key = "#{VolunteerFeedCache.namespace}:#{feed}:#{feed == :bounties ? VolunteerTask.business_date : 'rows'}"
    expect(REDIS.ttl(key)).to be_between(7190, 7200)
    JSON.parse(REDIS.hget(key, 'json'))
  end

  def task(title, **fields)
    VolunteerTask.create!({ title: title, description: 'Set up workbenches' }.merge(fields))
  end

  def credit(member, points, status = 'approved')
    VolunteerCredit.create!(member_id: member.id, credit_value: points, status: status, description: 'Community work')
  end

  it 'shares warm rows, filtered and empty views between independent request sessions without reading source collections' do
    shop = create(:shop, name: 'Wood Shop')
    tool = create(:tool, name: 'Lathe', shop: shop)
    task('Sweep', shop_id: shop.id, prerequisite_tool_ids: [tool.id.to_s])
    VolunteerEvent.create!(title: 'Open house', credit_value: 3, shop_id: shop.id)
    expect(cached(:bounties).dig('kiosk', 'tasks').first).to include('prerequisite_tools' => ['Lathe'])
    initial_keys = REDIS.scan_each(match: "#{VolunteerFeedCache.namespace}:bounties:*").to_a.sort
    2.times do
      client = ActionDispatch::Integration::Session.new(Rails.application)
      reads = measure_reservation_reads do
        { 'WOOD' => ['Open house', 'Sweep'], 'metal' => [] }.each do |filter, titles|
          client.get '/volunteer/bounties.json', params: view.merge(shop: filter)
          expect(client.response.parsed_body.fetch('opportunities').pluck('title')).to eq(titles)
        end
      end
      expect(reads[:commands].map(&:last) & %w[volunteer_tasks volunteer_events tools shops fix_tickets]).to be_empty
    end
    expect(REDIS.scan_each(match: "#{VolunteerFeedCache.namespace}:bounties:*").to_a.sort).to eq(initial_keys)
    tool.set(disabled: true)
    shop.update!(disabled: true)
    expect(cached(:bounties).fetch('public').first).to include('shop_name' => nil, 'prerequisite_tools' => [])
    expect(VolunteerFeeds.bounty_view(cached(:bounties), kiosk: true, shop: 'wood')).to eq('tasks' => [], 'opportunities' => [])
  end

  it 'preserves weekday priority, active tickets and the ten-row limit across task and event changes' do
    record = task('Weekday work', status: 'repeatable', day_of_week: VolunteerTask.business_date.wday)
    ticket = create(:fix_ticket, reporter_id: member.id)
    repair = task('Repair bench', ticket_id: ticket.id)
    VolunteerFeedCache.batch { 11.times { |n| VolunteerEvent.create!(title: format('Event %02d', n), credit_value: 4) } }
    data = cached(:bounties).fetch('kiosk')
    expect(data.fetch('opportunities').pluck('title')).to eq(['Weekday work', *(0..8).map { |n| format('Event %02d', n) }])
    expect(data.fetch('tasks').pluck('title')).to contain_exactly(record.title, repair.title)
    ticket.set(status: 'resolved')
    record.set(status: 'claimed')
    expect(cached(:bounties).dig('kiosk', 'tasks')).to be_empty
    record.set(status: 'available')
    expect(cached(:bounties).dig('kiosk', 'tasks').pluck('title')).to eq(['Weekday work'])
    record.destroy!
    expect(cached(:bounties).dig('kiosk', 'tasks')).to be_empty
  end

  it 'overwrites totals for awards, reversals, deletes, renames, merges and public count changes' do
    other = create(:member, :current, firstname: 'Terry', lastname: 'Public')
    award = credit(member, 4.25)
    credit(other, 2.25)
    expect(cached(:leaderboard).fetch('kiosk').first).to include('name' => 'Casey E.', 'lifetime_credits' => 4.25)
    reversal = credit(member, -3, 'reversal')
    expect(cached(:leaderboard).fetch('kiosk').pluck('name')).to eq(['Terry P.', 'Casey E.'])
    award.update!(credit_value: 5.25)
    tied = [member, other].sort_by(&:id).map(&:fullname)
    expect(cached(:leaderboard).fetch('public').pluck('name')).to eq(tied)
    reversal.destroy!
    member.update!(firstname: 'River')
    SystemConfig.set('volunteer_leaderboard_top', 1)
    WelcomepiStation.create!(name: 'No grants', token_digest: Digest::SHA256.hexdigest(station_token))
    get '/volunteer/leaderboard.json', params: view
    expect(response.parsed_body).to eq([{ 'name' => 'River E.', 'rank' => 1, 'lifetime_credits' => 5.25 }])
    reads = measure_reservation_reads do
      get '/volunteer/leaderboard.json', params: view, headers: { Authorization: "Bearer #{station_token}" }
    end
    expect(response.parsed_body.length).to eq(2)
    expect(reads[:commands].map(&:last)).not_to include('volunteer_credits', 'members')
    member.set(merged_at: Time.current)
    expect(cached(:leaderboard).fetch('public').pluck('name')).to eq(['Terry Public'])
  end

  it 'publishes API task edits and credit approvals and reversals before the response completes' do
    sign_in create(:member, :admin, :current)
    post '/api/admin/volunteer_tasks', params: { title: 'Set up', description: 'Arrange benches' }
    expect(response).to have_http_status(:ok)
    id = response.parsed_body.fetch('id')
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Set up'])
    put "/api/admin/volunteer_tasks/#{id}", params: { title: 'Clean up' }
    expect(response).to have_http_status(:ok)
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Clean up'])
    post "/api/admin/volunteer_tasks/#{id}/cancel"
    expect(response).to have_http_status(:ok)
    expect(cached(:bounties).fetch('public')).to be_empty
    entry = credit(member, 1.25, 'pending')
    post "/api/admin/volunteer_credits/#{entry.id}/approve"
    expect(response).to have_http_status(:ok)
    expect(cached(:leaderboard).fetch('kiosk').pluck('lifetime_credits')).to eq([1.25])
    post "/api/admin/volunteer_credits/#{entry.id}/reverse", params: { reason: 'Duplicate award' }
    expect(response).to have_http_status(:ok)
    expect(cached(:leaderboard).fetch('kiosk').pluck('lifetime_credits')).to eq([0.0])
  end

  it 'starts a new date-specific cache at Manchester midnight while the prior key still has time left' do
    travel_to(Time.utc(2027, 11, 8, 4, 59)) do
      task('Sunday', status: 'repeatable', day_of_week: 0)
      task('Monday', status: 'repeatable', day_of_week: 1)
      expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Sunday'])
      old_key = "#{VolunteerFeedCache.namespace}:bounties:#{VolunteerTask.business_date}"
      travel 1.minute
      get '/volunteer/bounties.json', params: view
      expect(response.parsed_body.fetch('tasks').pluck('title')).to eq(['Monday'])
      expect(REDIS.ttl(old_key)).to be_positive
      expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Monday'])
    end
  end

  it 'coalesces an event closure and its credit awards into one committed rebuild of each feed' do
    admin = create(:member, :admin, :current)
    other = create(:member, :current)
    event = VolunteerEvent.create!(title: 'Open house', attendee_ids: [member.id, other.id])
    expect(VolunteerFeeds).to receive(:bounties).once.and_call_original
    expect(VolunteerFeeds).to receive(:leaderboard).once.and_call_original
    event.close!(admin)
    expect(cached(:bounties).dig('kiosk', 'opportunities')).to eq([])
    expect(cached(:leaderboard).fetch('kiosk').pluck('lifetime_credits')).to eq([1, 1])
  end

  it 'bypasses the warm value between database commit and publication and fences an older fill' do
    record = task('Original')
    VolunteerFeedCache.batch do
      record.update!(title: 'Committed')
      get '/volunteer/bounties.json', params: view
      expect(response.parsed_body.fetch('tasks').pluck('title')).to eq(['Committed'])
      expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Original'])
    end
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Committed'])
    key = "#{VolunteerFeedCache.namespace}:bounties:#{VolunteerTask.business_date}"
    REDIS.del(key)
    first = true
    allow(VolunteerFeeds).to receive(:bounties).and_wrap_original do |builder, day|
      older = builder.call(day)
      if first
        first = false
        record.update!(title: 'Latest')
      end
      older
    end
    get '/volunteer/bounties.json'
    expect(response.parsed_body.pluck('title')).to eq(['Latest'])
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Latest'])
  end

  it 'rebuilds from committed data after rollback and partially successful batches', requires_transactions: true do
    record = task('Committed')
    expect do
      VolunteerFeedCache.with_session(VolunteerTask) do |session|
        session.with_transaction do
          record.update!(title: 'Aborted')
          raise 'abort test transaction'
        end
      end
    end.to raise_error('abort test transaction')
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Committed'])
    expect do
      VolunteerFeedCache.batch do
        record.reload.update!(title: 'Saved')
        task('Invalid', status: 'broken')
      end
    end.to raise_error(Mongoid::Errors::Validations)
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Saved'])
  end

  it 'holds both feeds dirty through bulk cleanup and refills once per source' do
    old = task('Obsolete')
    original = credit(member, 2)
    expect(VolunteerFeeds).to receive(:bounties).once.and_call_original
    expect(VolunteerFeeds).to receive(:leaderboard).once.and_call_original
    VolunteerFeedCache.changing(:bounties, :leaderboard) do
      VolunteerTask.collection.find(_id: old.id).delete_one
      VolunteerCredit.collection.find(_id: original.id).delete_one
      task('New task')
      credit(member, 0.75)
      expect(cached(:leaderboard).fetch('kiosk').pluck('lifetime_credits')).to eq([2])
    end
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['New task'])
    expect(cached(:leaderboard).fetch('kiosk').pluck('lifetime_credits')).to eq([0.75])
  end

  it 'refills unreadable or incomplete cached JSON from the authoritative projection' do
    task('Sweep')
    key = "#{VolunteerFeedCache.namespace}:bounties:#{VolunteerTask.business_date}"
    ['broken', '{"public":[]}'].each do |damaged|
      REDIS.hset(key, 'json', damaged)
      get '/volunteer/bounties.json'
      expect(response.parsed_body.pluck('title')).to eq(['Sweep'])
      expect(cached(:bounties).fetch('public').pluck('title')).to eq(['Sweep'])
    end
  end

  it 'serves and saves during a Redis outage, then repairs the pre-outage value' do
    record = task('Original')
    offline = true
    allow(REDIS).to receive(:eval).and_wrap_original do |command, script, **args|
      raise Redis::CannotConnectError if offline && [VolunteerFeedCache::READ, VolunteerFeedCache::CHANGE].include?(script)
      command.call(script, **args)
    end
    expect(Rails.logger).to receive(:warn).with(/VolunteerFeedCache.*Redis unavailable/).at_least(:once)
    record.update!(title: 'While offline')
    get '/volunteer/bounties.json'
    expect(response.parsed_body.pluck('title')).to eq(['While offline'])
    offline = false
    get '/volunteer/bounties.json'
    expect(cached(:bounties).fetch('public').pluck('title')).to eq(['While offline'])
  end
end
