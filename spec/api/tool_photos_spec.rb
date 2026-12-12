require 'swagger_helper'

RSpec.describe 'Tool galleries', type: :request do
  let(:tool) { create(:tool) }
  let(:id) { tool.id.to_s }
  let(:actor) { create(:member, :admin, :current) }
  let(:photo_id) { ToolPhotos.new(tool).add('payload', actor: actor, request_id: SecureRandom.uuid) }
  let(:key) { photo_id }
  before do
    allow(ToolPhotoFile).to receive(:normalize).and_return('jpeg')
    allow(ToolPhotoFile).to receive(:upload).and_return('FABC')
    allow(ToolPhotoFile).to receive(:download).and_return('bytes')
  end

  path '/tools/{id}/photos' do
    post 'Add a tool photo as manager, board, admin or authorized checkout approver' do
      tags 'Tools'
      security [sessionAuth: []]
      consumes 'application/json'
      produces 'application/json'
      parameter name: :id, in: :path, type: :string
      parameter name: :body, in: :body, schema: { type: :object, required: %w[imageBase64 uploadId],
        properties: { imageBase64: { type: :string, format: :byte, description: 'JPEG or PNG up to 10 MiB, 25 MP' },
                      uploadId: { type: :string, format: :uuid } } }
      let(:body) { { imageBase64: 'payload', uploadId: SecureRandom.uuid } }
      before { sign_in actor }
      response '201', 'Stored or previously stored photo' do
        schema type: :object, required: ['photoId'], properties: { photoId: { type: :string } }
        run_test!
      end
      response('401', 'Session required') { before { sign_out actor }; run_test! }
      response('403', 'Outside upload scope') { before { actor.update!(role: 'member') }; run_test! }
      response('404', 'Unavailable tool') { let(:id) { 'bogus' }; run_test! }
      response('422', 'Invalid image or upload ID') { let(:body) { {} }; run_test! }
      response('503', 'Slack unavailable') do
        before { allow(ToolPhotoFile).to receive(:upload).and_raise(ToolPhotoFile::Unavailable) }
        run_test!
      end
    end
  end

  path '/tools/{id}/photos/{photo_id}' do
    parameter name: :id, in: :path, type: :string
    parameter name: :photo_id, in: :path, type: :string
    before { sign_in actor }
    get 'View a photo of a tool visible to the signed-in member' do
      tags 'Tools'
      security [sessionAuth: []]
      produces 'image/jpeg'
      response '200', 'Gallery image' do
        metadata[:response][:content] = { 'image/jpeg' => { schema: { type: :string, format: :binary } } }
        run_test!
      end
      response('401', 'Session required') { before { sign_out actor }; run_test! }
      response('404', 'Photo unavailable') { let(:photo_id) { 'missing' }; run_test! }
      response('503', 'Slack unavailable') do
        before { allow(ToolPhotoFile).to receive(:download).and_raise(ToolPhotoFile::Unavailable) }
        run_test!
      end
    end
    delete 'Unlink a photo as the tool manager, board or admin' do
      tags 'Tools'
      security [sessionAuth: []]
      produces 'application/json'
      response('204', 'Unlinked') { run_test! }
      response('401', 'Session required') { before { sign_out actor }; run_test! }
      response('403', 'Outside management scope') { before { actor.update!(role: 'member') }; run_test! }
      response('404', 'Unavailable photo') { let(:photo_id) { 'missing' }; run_test! }
    end
  end

  path '/tool/{id}/public/photo/{key}' do
    get 'Read the selected photograph of a public tool' do
      tags 'Public catalog'
      security []
      produces 'image/jpeg'
      parameter name: :id, in: :path, type: :string
      parameter name: :key, in: :path, type: :string
      response '200', 'Public JPEG, cacheable for seven days' do
        metadata[:response][:content] = { 'image/jpeg' => { schema: { type: :string, format: :binary } } }
        run_test!
      end
      response '302', 'Missing Slack file replaced by another daily selection' do
        before do
          2.times { ToolPhotos.new(tool).add('payload', actor: actor, request_id: SecureRandom.uuid) }
          allow(ToolPhotoFile).to receive(:download).and_raise(ToolPhotoFile::Missing)
          allow(Service::SlackConnector).to receive(:send_slack_message).and_return('ok' => true)
        end
        let(:key) { ToolPhotos.new(tool.reload).daily_id }
        run_test! do |response|
          expect(response.headers['Cache-Control']).to eq('no-store')
          expect(response.headers['Location']).to end_with(ToolPhotos.new(tool.reload).daily_url)
        end
      end
      response('404', 'Unavailable or unselected photo or hidden tool or shop') { let(:key) { 'missing' }; run_test! }
      response('503', 'Slack unavailable') do
        before { allow(ToolPhotoFile).to receive(:download).and_raise(ToolPhotoFile::Unavailable) }
        run_test!
      end
    end
  end

  path '/integrations/ledger/tools/{id}/photos' do
    post 'Import an approved Ledger submission' do
      tags 'Tools'
      description 'HMAC-SHA256 hex over timestamp, POST, full request path and raw JSON joined by LF. Five-minute clock tolerance. Submission ID is idempotent per tool.'
      consumes 'application/json'
      produces 'application/json'
      parameter name: :id, in: :path, type: :string
      parameter name: :'X-Ledger-Timestamp', in: :header, type: :string, required: true
      parameter name: :'X-Ledger-Signature', in: :header, type: :string, required: true
      parameter name: :body, in: :body, schema: { type: :object,
        required: %w[questId submissionId shopId imageBase64], properties: {
          questId: { type: :string }, submissionId: { type: :string }, shopId: { type: :string },
          imageBase64: { type: :string, format: :byte } } }
      before do
        allow(ENV).to receive(:[]).and_call_original
        allow(ENV).to receive(:[]).with('LEDGER_TOOL_PHOTO_SECRET').and_return('test-secret')
      end
      let(:body) { { questId: 'quest-2026', submissionId: SecureRandom.uuid, shopId: tool.shop_id.to_s, imageBase64: 'payload' } }
      let(:'X-Ledger-Timestamp') { Time.now.to_i.to_s }
      let(:'X-Ledger-Signature') do
        OpenSSL::HMAC.hexdigest('SHA256', 'test-secret',
          [send(:'X-Ledger-Timestamp'), 'POST', "/api/integrations/ledger/tools/#{id}/photos", body.to_json].join("\n"))
      end
      response '201', 'Stored once' do
        schema type: :object, required: ['photoId'], properties: { photoId: { type: :string } }
        run_test!
      end
      response('415', 'JSON required') do
        before do
          timestamp = Time.now.to_i.to_s
          uri = "/api/integrations/ledger/tools/#{id}/photos"
          signature = OpenSSL::HMAC.hexdigest('SHA256', 'test-secret', [timestamp, 'POST', uri, 'body'].join("\n"))
          post uri, params: 'body', headers: { 'Content-Type' => 'text/plain',
            'X-Ledger-Timestamp' => timestamp, 'X-Ledger-Signature' => signature }
        end
        it { expect(response.status).to eq(415) }
      end
      response('401', 'Invalid signature or stale request') { let(:'X-Ledger-Signature') { 'bad' }; run_test! }
      response('404', 'Missing tool') { let(:id) { 'missing' }; run_test! }
      response('409', 'Tool moved, hidden or out of service') { before { body[:shopId] = 'other' }; run_test! }
      response('422', 'Invalid payload') { before { body[:submissionId] = '' }; run_test! }
      response('503', 'Retry later') do
        before { allow(ToolPhotoFile).to receive(:upload).and_raise(ToolPhotoFile::Unavailable) }
        run_test!
      end
    end
  end
end
