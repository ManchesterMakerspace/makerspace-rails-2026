require 'rails_helper'

RSpec.describe 'Virtual makerspace tour', type: :request do
  let(:shop) { create(:shop, name: 'Print studio', floor_name: '1', color_id: '5', requestor_annotation: 'Bring paper') }
  let(:tool) { create(:tool, name: 'Press', shop: shop, description: 'Print posters', notes: 'Private combination', gdrive_id: 'folder_id') }
  let(:path) { "/api/tour/tools/#{tool.id}" }
  let(:member) { create(:member, :current) }

  before { allow(REDIS).to receive(:set).and_return(true) }

  def details
    get path
    expect(response).to have_http_status(:ok)
    expect(response.headers['Cache-Control']).to eq('private, no-store')
    expect(response.body).not_to match(/Private|outOfServiceNote|notes|usersChannel|photoIds|provisioning/i)
    response.parsed_body
  end

  it 'projects both floors, shared markers and unplaced tools without storage labels or arbitrary shape fields' do
    allow(Service::GoogleWorkspace).to receive(:cached_calendar_palette).and_return('5' => '#123456')
    upper_shop = create(:shop, floor_name: '2', color_id: '999')
    shape = [{ x: 0, y: 1, label: 'Private text' }, { x: 80, y: 1 }, { x: 50, y: 70 }]
    area = create(:location, shop: shop, name: 'Private name', kind: 'area', floor_name: '2', shape_points: shape)
    spot = create(:location, shop: shop, parent_id: area.id, x_pct: 45, y_pct: 30, kind: 'Private kind', icon: 'printer')
    tool.update!(location_id: spot.id)
    other = create(:tool, name: 'Cutter', shop: shop, location_id: spot.id, open: true)
    unplaced = create(:tool, shop: upper_shop)
    create(:tool, name: 'Private tool', shop: shop, location_id: spot.id, disabled: true)
    get '/api/tour'
    expect(response).to have_http_status(:ok)
    data = response.parsed_body
    expect(data.fetch('shops')).to contain_exactly(
      { 'id' => shop.id.to_s, 'name' => shop.name, 'floorName' => '1', 'color' => '#123456' },
      { 'id' => upper_shop.id.to_s, 'name' => upper_shop.name, 'floorName' => '2', 'color' => MapColors::DEFAULT_SHOP }
    )
    locations = data.fetch('locations').index_by { |location| location['id'] }
    expect(locations.fetch(area.id.to_s)['shapePoints']).to eq(shape.map { |point| point.slice(:x, :y).stringify_keys })
    expect(locations.fetch(spot.id.to_s)).to include('floorName' => '2', 'parentId' => area.id.to_s,
      'icon' => 'printer', 'xPct' => 45, 'yPct' => 30, 'toolIds' => [other.id.to_s, tool.id.to_s],
      'toolNames' => [other.name, tool.name])
    expect(data.fetch('tools').pluck('id')).to contain_exactly(other.id.to_s, tool.id.to_s, unplaced.id.to_s)
    expect(data['tools']).to include(hash_including('id' => unplaced.id.to_s, 'floorName' => '2', 'locationId' => nil))
    expect(response.body).not_to match(/Private|folder_id|Bring paper/)
  end

  it 'never exposes disabled tools, hidden shops or basement tools, including to admins with checkouts' do
    admin = create(:member, :admin, :current)
    hidden = create(:tool, shop: shop, disabled: true)
    create(:tool_checkout, member: admin, tool: hidden)
    basement_spot = create(:location, shop: shop, floor_name: 'B', x_pct: 10, y_pct: 10)
    excluded = [hidden, create(:tool, shop: create(:shop, disabled: true)),
      create(:tool, shop: create(:shop, floor_name: 'B')), create(:tool, shop: shop, location_id: basement_spot.id)]
    sign_in admin
    get '/api/tour'
    expect(response.parsed_body.fetch('shops').pluck('id')).to eq([shop.id.to_s])
    expect(response.parsed_body.fetch('locations')).to be_empty
    expect(response.parsed_body.fetch('tools')).to be_empty
    (excluded.map(&:id) + [BSON::ObjectId.new, 'invalid']).each do |id|
      get "/api/tour/tools/#{id}"
      expect(response).to have_http_status(:not_found)
      expect(response.body).to eq('Not Found')
      expect(response.headers['Cache-Control']).to include('no-store')
    end
  end

  it 'uses the daily public photo, shop annotation and effective wiki URL with separate outage flags' do
    shop.update!(out_of_service: true, out_of_service_note: 'Private work order')
    tool.update!(photos: [{ 'id' => SecureRandom.uuid, 'file' => 'Private Slack reference' }],
      checkout_training_plan_url: 'https://example.org/training')
    expect(details).to include('description' => tool.description, 'requestorAnnotation' => shop.requestor_annotation,
      'wikiUrl' => WikiUrlBuilder.tool_url(shop.name, tool.name), 'checkoutTrainingPlanUrl' => tool.checkout_training_plan_url,
      'outOfService' => false, 'shopOutOfService' => true, 'reservable' => true, 'photoUrl' => ToolPhotos.new(tool).daily_url)
    expect(response.body).not_to include('folder_id')
    tool.update!(photos: [], requestor_annotation: 'Bring ink', out_of_service: true, wiki_url: 'https://example.org/press')
    expect(details).to include('requestorAnnotation' => 'Bring ink', 'wikiUrl' => tool.wiki_url,
      'photoUrl' => nil, 'outOfService' => true)
    tool.set(wiki_url: 'javascript:alert(1)', checkout_training_plan_url: 'https://user:password@example.org')
    expect(details).to include('wikiUrl' => nil, 'checkoutTrainingPlanUrl' => nil)
  end

  it 'distinguishes checkout and reservation prerequisites and redacts references that cannot be toured' do
    required = create(:tool, shop: shop)
    hidden = create(:tool, shop: shop, disabled: true, name: 'Private fixture')
    elsewhere = create(:tool, shop: create(:shop, disabled: true), name: 'Private cutter')
    tool.update!(prerequisite_ids: [required, hidden, elsewhere].map { |record| record.id.to_s } + [BSON::ObjectId.new.to_s],
      reservation_prerequisite_tool_ids: [hidden.id.to_s])
    expect(details).to include('prerequisiteNames' => [required.name] + ['Unavailable tool'] * 3,
      'reservationPrerequisiteNames' => ['Unavailable tool', tool.name])
    sign_in create(:member, :admin, :current)
    tool.update!(open: true)
    expect(details.fetch('reservationPrerequisiteNames')).to eq(['Unavailable tool'])
    expect(response.parsed_body).not_to have_key('requestCheckoutUrl')
  end

  it 'checks the viewer only, independently of Drive, and offers the existing form without changing checkout eligibility' do
    create(:tool_checkout, member: create(:member, :current), tool: tool)
    sign_in member
    link = "/tools/#{tool.id}/request-checkout"
    expect(details).to include('checkedOut' => false, 'requestCheckoutUrl' => link)
    expect(response.parsed_body).not_to have_key('gdriveId')
    checkout = create(:tool_checkout, member: member, tool: tool)
    expect(details).to include('checkedOut' => true)
    expect(response.parsed_body).not_to have_key('requestCheckoutUrl')
    checkout.set(expires_on: Date.current - 2.days)
    expect(details).to include('checkedOut' => false, 'requestCheckoutUrl' => link)
    checkout.set(expires_on: nil, revoked_at: Time.current)
    expect(details).to include('checkedOut' => false, 'requestCheckoutUrl' => link)
    expect(ToolCheckoutRequest.where(member_id: member.id)).to be_empty
  end

  it 'only exposes the folder ID after complete provisioning at the current email' do
    expect(Service::GoogleDrive).not_to receive(:load_gdrive)
    member.set(provisioning_email: member.email, google_resources_access_confirmed_at: Time.current)
    sign_in member
    expect(details).not_to have_key('gdriveId')
    member.set(google_transfer_access_confirmed_at: Time.current)
    expect(details).to include('gdriveId' => tool.gdrive_id)
    member.set(provisioning_email: 'old@example.org')
    expect(details).not_to have_key('gdriveId')
    member.set(provisioning_email: member.email, google_provisioning_blocked_at: Time.current)
    expect(details).not_to have_key('gdriveId')
  end

  it 'shows public titles without exposing a protected board, then personalizes claim links for the session' do
    prerequisite = create(:tool, shop: shop)
    attributes = { shop_id: shop.id, description: 'Private instructions', affected_tool_ids: [tool.id.to_s] }
    first = VolunteerTask.create!(attributes.merge(title: 'Clean the bed'))
    second = VolunteerTask.create!(attributes.merge(title: 'Change the belt', prerequisite_tool_ids: [prerequisite.id.to_s]))
    VolunteerTask.create!(attributes.merge(title: 'Private closed task', status: 'completed'))
    SystemConfig.set('volunteer_bounty_token_enabled', 'true')
    SystemConfig.set('volunteer_bounty_token', 'Private token')
    expect(details.fetch('bounties')).to eq([first, second].map { |task| { 'title' => task.title, 'url' => nil } })
    expect(response.body).not_to include(first.id.to_s)
    sign_in member
    expect(details.fetch('bounties')).to eq([{ 'title' => first.title, 'url' => "/volunteer/tasks/#{first.id}" }])
    create(:tool_checkout, member: member, tool: prerequisite)
    expect(details.fetch('bounties').pluck('url')).to eq([first, second].map { |task| "/volunteer/tasks/#{task.id}" })
    sign_out member
    sign_in create(:member, :expired)
    expect(details.fetch('bounties')).to be_empty
  end
end
