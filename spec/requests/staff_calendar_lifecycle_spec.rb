require 'rails_helper'

RSpec.describe 'Staff event creation through the portal API', type: :request, requires_transactions: true do
  let(:calendar) { 'calendar@example.test' }
  let(:client) { instance_double(Google::Apis::CalendarV3::CalendarService) }
  let(:creator) { create(:member, role: 'resource_manager') }
  let(:other) { create(:member, role: 'board_member') }
  let(:root) { '/api/admin/staff_events' }
  let(:timing) { { requestId: SecureRandom.uuid, localStart: '2027-04-12T12:00', duration: 2 } }

  before do
    allow(GoogleEvent).to receive(:calendar_id).and_return(calendar)
    allow(Service::GoogleWorkspace).to receive(:calendar).and_return(client)
    allow(Service::MemberProvisioning).to receive(:invite_slack)
    allow(client).to receive(:insert_event).with(calendar, anything, send_updates: 'none') do |_, body, **|
      @remote = body.tap { |r| r.etag = 'version-1' }
    end
    allow(client).to receive(:get_event) { @remote }
    allow(client).to receive(:patch_event) do |_, id, body, **options|
      expect(id).to eq(@remote.id)
      expect(options[:options][:header]).to eq('If-Match' => @remote.etag)
      @remote = body.tap { |r| r.id = id; r.etag = @remote.etag.next }
    end
  end

  it 'resumes only the creator’s hold, moves it across a conflict, and publishes that same occurrence' do
    sign_in creator
    post "#{root}/drafts", params: timing, as: :json
    expect(response).to have_http_status(:ok)
    draft = response.parsed_body.fetch('event')
    expect(draft).to include('portalState' => 'draft', 'creatorId' => creator.id.to_s, 'visibility' => 'private')
    google_id = @remote.id
    id = draft.fetch('id')
    post "#{root}/drafts", params: timing, as: :json
    expect(response.parsed_body.dig('event', 'id')).to eq(id)
    expect(client).to have_received(:insert_event).once

    sign_out creator
    sign_in other
    get "#{root}/drafts", as: :json
    expect(response.parsed_body.fetch('drafts')).to be_empty
    delete "#{root}/#{id}/cancel", as: :json
    expect(response).to have_http_status(:forbidden)
    sign_out other
    sign_in creator
    get "#{root}/drafts", as: :json
    expect(response.parsed_body.fetch('drafts').pluck('id')).to eq([id])

    GoogleEvent.create!(calendar_id: calendar, google_event_id: 'overlap', name: 'Other workshop',
      starts_at: Time.utc(2027, 4, 12, 19), ends_at: Time.utc(2027, 4, 12, 20), status: 'confirmed')
    details = timing.merge(localStart: '2027-04-12T14:00', name: 'Open studio', summary: 'Try the studio', venueLabel: 'Studio')
    patch "#{root}/#{id}/hold", params: details, as: :json
    expect(response).to have_http_status(:ok)
    expect(response.parsed_body.fetch('conflicts').pluck('name')).to eq(['Other workshop'])
    expect(@remote.start.date_time.to_time.utc).to eq(Time.utc(2027, 4, 12, 18))
    expect(@remote.visibility).to eq('private')

    patch "#{root}/#{id}/publish", params: details, as: :json
    expect(response).to have_http_status(:ok)
    expect(response.parsed_body.fetch('event')).to include('id' => id, 'portalState' => 'published', 'visibility' => 'public',
      'status' => 'confirmed', 'editId' => id, 'name' => 'Open studio')
    expect(@remote.id).to eq(google_id)
    expect(@remote.extended_properties.private['portalCreator']).to eq(creator.id.to_s)
    get "#{root}/Google/#{id}", as: :json
    expect(response.parsed_body).to include('summary' => 'Try the studio', 'creatorName' => creator.fullname)
    expect(AuditLog.where(resource_id: BSON::ObjectId.from_string(id)).pluck(:event_type)).to contain_exactly(
      'calendar_event_created', 'calendar_event_edited', 'calendar_event_published')
  end
end
