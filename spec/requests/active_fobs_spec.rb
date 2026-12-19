require 'rails_helper'

RSpec.describe 'Active fobs', type: :request do
  let(:admin) { create(:member, :admin) }
  let(:member) { create(:member) }
  let(:zone) { ActiveFobs::ZONE }

  def card(holder, expiry, validity = 'activeMember')
    Card.collection.insert_one(uid: SecureRandom.hex(5), member_id: holder.id,
      expiry: expiry && (expiry.to_r * 1000).floor, validity: validity)
  end

  it 'counts cards once and restricts the member list to the same local day' do
    sign_in admin
    start = zone.local(2029, 3, 11)
    travel_to(start - 1.hour) do
      card(member, start)
      card(member, start.tomorrow - 1.second, 'nonMember')
      card(admin, start.tomorrow)
      card(admin, Time.current)
      card(admin, nil)
      %w[expired revoked lost stolen suspended pending].each { |s| card(admin, start, s) }
      get '/api/admin/analytics/active_fobs'
      expect(response).to have_http_status(:ok)
      data = response.parsed_body
      expect(data['total']).to eq(3)
      expect(data['dates'].first).to eq('date' => '2029-03-11', 'activeMember' => 1, 'nonMember' => 1)
      expect(data['reasons'].sum { |row| row['count'] }).to eq(3)
      get '/api/members', params: { fobExpiresOn: '2029-03-11' }
      expect(response.headers['total-items'].to_i).to eq(1)
      expect(response.parsed_body.map { |row| row['id'] }).to eq([member.id.to_s])
    end
  end

  it 'filters by the chart reason including estimates, with one row per holder and same-card date matching' do
    sign_in create(:member, role: 'board_member')
    start = zone.local(2030, 7, 1)
    member.set(expiration_reason: 'complimentary', reason_expiry: start.to_i * 1000)
    card(member, start)
    card(member, start)
    card(member, start.tomorrow, 'nonMember')
    card(admin, start, 'nonMember')
    card(admin, 1.day.ago)
    card(admin, start, 'lost')
    get '/api/admin/analytics/active_fobs'
    expect(response.parsed_body['reasons']).to match_array([
      { 'reason' => 'complimentary', 'count' => 2, 'estimated' => 0 },
      { 'reason' => 'nonmember', 'count' => 2, 'estimated' => 2 }
    ])
    get '/api/members', params: { fobReason: 'complimentary' }
    expect(response.headers['total-items'].to_i).to eq(1)
    expect(response.parsed_body.pluck('id')).to eq([member.id.to_s])
    get '/api/members', params: { fobReason: 'nonmember', fobExpiresOn: '2030-07-01' }
    expect(response.parsed_body.pluck('id')).to eq([admin.id.to_s])
    get '/api/members', params: { fobReason: 'unrecorded' }
    expect(response.parsed_body).to eq([])
  end

  it 'rejects unknown reasons and limits reason searches to analytics staff' do
    sign_in admin
    get '/api/members', params: { fobReason: 'unknown' }
    expect(response).to have_http_status(422)
    sign_in member
    get '/api/members', params: { fobReason: 'other' }
    expect(response).to have_http_status(:forbidden)
  end

  it 'includes only future expirations on the current calendar date' do
    now = zone.local(2029, 8, 1, 12)
    card(admin, now)
    card(member, now + Rational(1, 1000), 'nonMember')
    query = ActiveFobs.new(now)
    expect(query.holders('2029-08-01')).to eq([member.id])
    expect(query.snapshot[:dates]).to eq([{ date: '2029-08-01', activeMember: 0, nonMember: 1 }])
  end

  it 'allows the board to see an empty snapshot and empty directory match' do
    sign_in create(:member, role: 'board_member')
    get '/api/admin/analytics/active_fobs'
    expect(response.parsed_body).to include('total' => 0, 'dates' => [], 'reasons' => [])
    get '/api/members', params: { fobExpiresOn: '2029-01-01' }
    expect(response.parsed_body).to eq([])
  end

  it 'does not extend directory access to fob analytics for Resource Managers' do
    sign_in create(:member, role: 'resource_manager')
    get '/api/admin/analytics/active_fobs'
    expect(response).to have_http_status(:forbidden)
    get '/api/members', params: { fobExpiresOn: '2029-01-01' }
    expect(response).to have_http_status(:forbidden)
    get '/api/members', params: { fobReason: 'cash_check' }
    expect(response).to have_http_status(:forbidden)
  end

  it 'matches both hours during fall back and excludes the next midnight' do
    start = zone.local(2029, 11, 4)
    card(member, start + 24.hours)
    card(admin, start.tomorrow)
    expect(ActiveFobs.new(start - 1.hour).holders('2029-11-04')).to eq([member.id])
  end

  it 'uses the primary source for shared terms and an independent reason for a later extension' do
    expiry = 2.months.from_now.to_i * 1000
    key = admin.id.to_s
    Group.collection.insert_one(groupName: key, expiry: expiry)
    admin.set(groupName: key, expirationTime: expiry, reason_expiry: expiry, expiration_reason: 'subscription')
    member.set(groupName: key, expirationTime: expiry)
    evidence = FobExpirationReasons.new([member.id])
    expect(evidence.lookup(member.id, expiry, 'activeMember')).to eq(['subscription', false])
    member.set(expirationTime: expiry + 1000, reason_expiry: expiry + 1000, expiration_reason: 'complimentary')
    expect(FobExpirationReasons.new([member.id]).lookup(member.id, expiry + 1000, 'activeMember')).to eq(['complimentary', false])
  end

  it 'splits the old paid reason by invoice and keeps subscriptions and unknown methods separate' do
    sign_in admin
    finish = 1.month.from_now.change(usec: 0)
    expiry = finish.to_i * 1000
    [
      { transaction_id: 'prepaid' },
      { membership_paid_confirmed_at: Time.current },
      { subscription_id: 'monthly', transaction_id: 'recurring' },
      {},
      nil
    ].each_with_index do |fields, index|
      holder = create(:member)
      holder.set(expiration_reason: 'paid', reason_expiry: expiry)
      card(holder, finish)
      invoice = Invoice.collection.insert_one(fields.merge(settled_at: Time.current)) if fields
      MembershipPaidCreditEntry.collection.insert_one(member_id: holder.id, invoice_id: invoice&.inserted_id,
        action: 'application', occurred_at: Time.current, coverage_end: finish, source_key: "history-#{index}")
    end
    get '/api/admin/analytics/active_fobs'
    expect(response.parsed_body['reasons']).to match_array([
      { 'reason' => 'braintree_prepaid', 'count' => 1, 'estimated' => 0 },
      { 'reason' => 'cash_check', 'count' => 2, 'estimated' => 1 },
      { 'reason' => 'subscription', 'count' => 1, 'estimated' => 0 },
      { 'reason' => 'unrecorded', 'count' => 1, 'estimated' => 0 }
    ])
  end

  it 'prefers exact history to a subscription estimate' do
    expiry = 2.months.from_now.to_i * 1000
    member.set(subscription: true)
    AuditLog.collection.insert_one(subject_id: member.id, resource_type: 'Member', created_at: Time.current,
      event_type: 'earned_membership_renewed', field_changes: { expirationTime: [nil, expiry] })
    evidence = FobExpirationReasons.new([member.id])
    expect(evidence.lookup(member.id, expiry, 'activeMember')).to eq(['earned', false])
    expect(evidence.lookup(member.id, expiry + 1, 'activeMember')).to eq(['subscription', true])
  end

  it 'prefers a matching active earned term over a subscription flag' do
    member.set(subscription: true)
    start = Time.current
    earned = EarnedMembership.collection.insert_one(member_id: member.id, status: 'active').inserted_id
    req = EarnedMembership::Requirement.collection.insert_one(earned_membership_id: earned, term_length: 2).inserted_id
    EarnedMembership::Term.collection.insert_one(requirement_id: req, satisfied: false, start_date: start)
    evidence = FobExpirationReasons.new([member.id])
    expect(evidence.lookup(member.id, (start + 2.months).to_i * 1000, 'activeMember')).to eq(['earned', true])
    expect(evidence.lookup(member.id, (start + 3.months).to_i * 1000, 'activeMember')).to eq(['unrecorded', false])
  end

  it 'validates manual date edits, renewal terms and Other descriptions' do
    sign_in admin
    [{ renew: '' }, { expirationTime: 'invalid' }, { expirationTime: 123, renewalReason: 'bogus' },
      { expirationTime: 123, renewalReason: 'other', renewalReasonDescription: '   ' }].each do |edit|
      put "/api/admin/members/#{member.id}", params: edit, as: :json
      expect(response).to have_http_status(422)
    end
  end

  it 'rejects missing reasons before applying other profile changes' do
    sign_in admin
    put "/api/admin/members/#{member.id}", params: { renew: 1, firstname: 'Unsaved' }, as: :json
    expect(response).to have_http_status(422)
    expect(member.reload.firstname).not_to eq('Unsaved')
  end

  it 'preserves each new reason until a different expiration is set', requires_transactions: true do
    sign_in admin
    paid_balance = member.continuous_paid_membership_months
    %w[manual complimentary class nonmember correction other].each_with_index do |reason, index|
      expiry = (index + 1).months.from_now.to_i * 1000
      put "/api/admin/members/#{member.id}", params: { expirationTime: expiry,
        renewalReason: reason, renewalReasonDescription: 'private detail' }, as: :json
      expect(response).to have_http_status(:ok)
      expect(member.reload.reason_expiry).to eq(expiry)
      expect(member.expiration_reason).to eq(reason)
      expect(member.continuous_paid_membership_months).to eq(paid_balance)
    end
    member.update!(expirationTime: 1.year.from_now.to_i * 1000)
    expect(member.reload.expiration_reason).to be_nil
  end

  it 'keeps Other details in staff audit only', requires_transactions: true do
    sign_in admin
    put "/api/admin/members/#{member.id}", params: { renew: 1, renewalReason: 'other',
      renewalReasonDescription: '  private explanation  ' }, as: :json
    expect(response).to have_http_status(:ok)
    expect(member.reload.expiration_reason).to eq('other')
    expect(member.reason_expiry).to eq(member.expirationTime)
    expect(response.body).not_to include('private explanation')
    entry = AuditLog.find_by(event_type: 'membership_expiration_changed')
    expect(entry.after_snapshot['description']).to eq('private explanation')
    expect(AuditLog.pluck(:slack_message).join).not_to include('private explanation')
  end

  it 'rolls back if the audit fails', requires_transactions: true do
    allow(Service::AuditLogger).to receive(:log).and_return(nil)
    before = member.expirationTime
    expect {
      MembershipExpirationChange.apply!(member, { renew: 1 }, actor: admin, reason: 'manual', description: nil)
    }.to raise_error(Error::UnprocessableEntity)
    expect(member.reload.expirationTime).to eq(before)
  end
end
