require 'rails_helper'

RSpec.describe 'Tool photos', type: :request do
  let(:tool) { create(:tool, open: true) }
  let(:member) { create(:member, :current) }
  let(:gallery) { ToolPhotos.new(tool) }
  let(:path) { "/api/tools/#{tool.id}/photos" }
  let(:image) { Base64.strict_encode64(Rails.root.join('app/assets/images', 'FilledLaserableLogo.svg').binread) }
  let(:upload) { { uploadId: SecureRandom.uuid, imageBase64: image } }
  let(:cache) { ActiveSupport::Cache::MemoryStore.new }

  before do
    allow(Rails).to receive(:cache).and_return(cache)
    allow(ToolPhotoFile).to receive(:normalize).and_return('image')
    allow(ToolPhotoFile).to receive(:upload).and_return('FPRIVATE', 'FSECOND')
    allow(ToolPhotoFile).to receive(:download).and_return('bytes')
  end

  it 'decodes a bounded PNG as JPEG and refuses a disguised SVG' do
    allow(ToolPhotoFile).to receive(:normalize).and_call_original
    png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
    expect(ToolPhotoFile.normalize(png)).to start_with("\xFF\xD8".b)
    expect { ToolPhotoFile.normalize(image) }.to raise_error(ToolPhotoFile::Invalid)
    expect { ToolPhotoFile.normalize('!') }.to raise_error(ToolPhotoFile::Invalid)
  end

  it 'uses tool authority even for open tools, protects Slack IDs and prevents replay after removal' do
    sign_in member
    post path, params: upload, as: :json
    expect(response.status).to eq(403)
    create(:checkout_approver, member: member, tool_ids: [tool.id.to_s])
    2.times do
      post path, params: upload, as: :json
      expect(response.status).to eq(201)
    end
    id = response.parsed_body.fetch('photoId')
    expect(tool.reload.photo_ids).to eq([id])
    expect(tool.photos.to_json).not_to include('FPRIVATE')
    get '/api/workshops'
    row = response.parsed_body['workshops'].flat_map { |shop| shop['tools'] }.find { |t| t['id'] == tool.id.to_s }
    expect(row).to include('canAddPhoto' => true, 'canRemovePhoto' => false, 'photoIds' => [id])
    get "#{path}/#{id}"
    expect(response.body).to eq('bytes')
    delete "#{path}/#{id}", as: :json
    expect(response.status).to eq(403)
    member.update!(role: 'resource_manager', resource_manager_shop_ids: [tool.shop_id.to_s])
    delete "#{path}/#{id}", as: :json
    expect(response.status).to eq(204)
    post path, params: upload, as: :json
    expect(tool.reload.photos).to be_empty
    expect(ToolPhotoFile).to have_received(:upload).once
  end

  it 'allows ordinary readers and blocks writes by a manager from another shop' do
    id = gallery.add(image, request_id: SecureRandom.uuid, actor: member)
    sign_in member
    get "#{path}/#{id}"
    expect(response.status).to eq(200)
    expect(response.headers['Cache-Control']).to include('no-store')
    member.update!(role: 'resource_manager', resource_manager_shop_ids: [create(:shop).id.to_s])
    post path, params: upload, as: :json
    expect(response.status).to eq(403)
    delete "#{path}/#{id}", as: :json
    expect(response.status).to eq(403)
    tool.set(disabled: true)
    get "#{path}/#{id}"
    expect(response.status).to eq(404)
  end

  it 'treats a Slack file error differently from a token failure' do
    client = double
    allow(ToolPhotoFile).to receive(:client).and_return(client)
    allow(client).to receive(:files_info).and_raise(Slack::Web::Api::Errors::SlackError.new('invalid_auth'))
    expect { ToolPhotoFile.verify('F1') }.to raise_error(ToolPhotoFile::Unavailable)
    allow(client).to receive(:files_info).and_raise(Slack::Web::Api::Errors::SlackError.new('file_not_found'))
    expect { ToolPhotoFile.verify('F1') }.to raise_error(ToolPhotoFile::Missing)
  end

  it 'logs the bot permission fix without recording a failed upload or exposing Slack details' do
    member.update!(role: 'board_member')
    sign_in member
    stubs = Faraday::Adapter::Test::Stubs.new
    stubs.post('/api/files.getUploadURLExternal') do
      [200, { 'Content-Type' => 'application/json' },
       { ok: false, error: 'missing_scope', needed: 'files:write', provided: 'private-details' }.to_json]
    end
    client = Slack::Web::Client.new(token: 'xoxb-test-secret')
    client.send(:connection).builder.adapter(:test, stubs)
    allow(ToolPhotoFile).to receive(:client).and_return(client)
    allow(ToolPhotoFile).to receive(:upload).and_call_original
    allow(Rails.logger).to receive(:warn)

    post path, params: upload, as: :json

    stubs.verify_stubbed_calls
    expect(response.status).to eq(503)
    expect(response.parsed_body).to eq('error' => 'Photo service unavailable. Please retry.')
    expect(tool.reload.photos).to be_empty
    expect(tool.photo_receipts).to be_empty
    expect(Rails.logger).to have_received(:warn).with(a_string_including('MissingScope', 'files:write', 'reinstall'))
    expect(Rails.logger).not_to have_received(:warn).with(/private-details|xoxb-test-secret/)
  end

  it 'preserves prior entries when Slack rejects an upload' do
    member.update!(role: 'board_member')
    sign_in member
    post path, params: upload, as: :json
    allow(ToolPhotoFile).to receive(:upload).and_raise(ToolPhotoFile::Unavailable)
    post path, params: upload.merge(uploadId: SecureRandom.uuid), as: :json
    expect(response.status).to eq(503)
    expect(tool.reload.photos.size).to eq(1)
  end

  it 'rotates at Eastern midnight and caches only current visible image bytes' do
    html = "/tool/#{tool.id}/public.html"
    get html
    expect(response.body).not_to include('class="tool-photo"')
    etag = response.headers['ETag']
    3.times { gallery.add(image, request_id: SecureRandom.uuid, actor: member) }
    tool.reload
    travel_to Time.utc(2026, 12, 12, 4, 59)
    get html, headers: { 'If-None-Match' => etag }
    expect(response.status).to eq(200)
    url = Nokogiri::HTML(response.body).at_css('img.tool-photo')['src']
    expect(url).to end_with(tool.photo_ids.sample(random: Random.new(20261211)))
    expect(response.body).not_to include('FPRIVATE')
    other = (tool.photo_ids - [gallery.daily_id]).first
    get "/api/tool/#{tool.id}/public/photo/#{other}"
    expect(response.status).to eq(404)
    expect(response.headers['Cache-Control']).to eq('no-store')
    2.times do
      get url
      expect(response.body).to eq('bytes')
      expect(response.headers['Cache-Control']).to include('public', 'max-age=604800', 's-maxage=604800')
      expect(response.headers['Set-Cookie']).to be_nil
    end
    expect(ToolPhotoFile).to have_received(:download).once
    travel_to Time.utc(2026, 12, 12, 5)
    get html
    expect(response.body).to include(tool.photo_ids.sample(random: Random.new(20261212)))
    tool.shop.set(disabled: true)
    get url
    expect(response.status).to eq(404)
    expect(response.headers['Cache-Control']).to eq('no-store')
  end

  it 'only unlinks confirmed missing files, retries failed alerts and ignores repeated events' do
    2.times { gallery.add(image, request_id: SecureRandom.uuid, actor: member) }
    allow(ToolPhotoFile).to receive(:verify).and_raise(ToolPhotoFile::Unavailable)
    ToolPhotoValidationJob.perform_now
    expect(tool.reload.photos.size).to eq(2)
    allow(Service::SlackConnector).to receive(:send_slack_message).and_return(nil, { 'ok' => true })
    2.times { ToolPhotos.deleted('FPRIVATE') }
    expect(tool.reload.photos.size).to eq(1)
    expect(tool.photo_alerts.size).to eq(1)
    allow(ToolPhotoFile).to receive(:verify).and_return({})
    ToolPhotoValidationJob.perform_now
    expect(tool.reload.photo_alerts).to be_empty
    expect(Service::SlackConnector).to have_received(:send_slack_message).with(
      a_string_including(tool.name), Service::SlackConnector.logs_channel, any_args).twice
  end
end
