require 'swagger_helper'

RSpec.describe 'WelcomePi station administration', type: :request do
  let(:admin) { create(:member, :admin, :current) }
  let(:secret) { '2' * 64 }
  let(:device) { WelcomepiStation.create!(name: 'Old bench', token_digest: Digest::SHA256.hexdigest('1' * 64),
    created_at: Time.current, modified_at: Time.current) }
  let(:shop) { create(:shop) }
  let(:tool) { create(:tool, shop: shop) }
  let(:grant) { { shop_id: shop.id.to_s, whole_shop: false, tool_ids: [tool.id.to_s] } }
  grant_schema = { type: :object, required: %w[shop_id whole_shop tool_ids], properties: {
    shop_id: { type: :string }, whole_shop: { type: :boolean }, tool_ids: { type: :array, items: { type: :string } }
  } }
  fields = { name: { type: :string }, token: { type: :string, pattern: '^[a-fA-F0-9]{64}$', writeOnly: true },
    revision: { type: :integer }, grants: { type: :array, items: grant_schema } }
  record = { type: :object, required: %w[id name grants revision created_at modified_at], properties: fields.except(:token).merge(
    id: { type: :string }, created_at: { type: :string, format: 'date-time' }, modified_at: { type: :string, format: 'date-time' }) }

  [['get', '', :index, 200], ['post', '', :create, 201], ['patch', '/{id}', :update, 200],
   ['post', '/{id}/replace_token', :replace_token, 200], ['delete', '/{id}', :destroy, 204]].each do |verb, suffix, act, status|
    path "/admin/welcomepi_stations#{suffix}" do
      public_send(verb, "#{act.to_s.humanize} WelcomePi stations (admin only)") do
        tags 'System configuration'
        security [sessionAuth: []]
        consumes 'application/json'
        produces 'application/json'
        parameter name: :id, in: :path, type: :string, required: true unless suffix.empty?
        required = { create: %w[name token], update: %w[revision], replace_token: %w[token revision], destroy: %w[revision] }
        if required[act]
          allowed = { create: %i[name token grants], update: %i[name grants revision], replace_token: %i[token revision], destroy: [:revision] }
          parameter name: :station, in: :body, schema: { type: :object, required: required[act], properties: fields.slice(*allowed[act]) }
        end
        let(:resource) { '/api/admin/welcomepi_stations' + suffix.sub('{id}') { device.id.to_s } }
        let(:body) { { index: {}, create: { name: 'Bench', token: secret }, update: { name: 'Saw station', revision: 1, grants: [grant] },
          replace_token: { token: secret, revision: 1 }, destroy: { revision: 1 } }.fetch(act) }

        response status.to_s, 'Station operation accepted' do
          schema(act == :index ? { type: :array, items: record } : record) unless act == :destroy
          it 'returns the public record and audits every mutation', requires_transactions: act != :index do |example|
            sign_in admin
            device if act == :index
            public_send(verb, resource, params: body, as: :json)
            assert_response_matches_metadata(example.metadata)
            expect(response.body).not_to include('token_digest', secret, Digest::SHA256.hexdigest(secret))
            unless act == :index
              audit = AuditLog.where(actor_id: admin.id, resource_type: 'WelcomepiStation').to_a.sole
              expect(audit.attributes.to_s).not_to include(secret, Digest::SHA256.hexdigest(secret))
              case act
              when :create then expect(WelcomepiStation.authenticate(secret).configuration[:grants]).to eq([])
              when :replace_token then expect(WelcomepiStation.authenticate('1' * 64)).to be_nil
              when :destroy then expect(WelcomepiStation.where(id: device.id)).not_to exist
              when :update then expect(response.parsed_body['grants']).to eq([grant.stringify_keys])
              end
            end
          end
        end

        response '401', 'Member session required' do
          it 'requires sign-in' do |example|
            public_send(verb, resource, params: body, as: :json)
            assert_response_matches_metadata(example.metadata)
          end
        end
        response '403', 'Administrator role required' do
          it 'rejects board and ordinary members' do |example|
            %w[board_member member].each do |role|
              sign_in create(:member, :current, role: role)
              public_send(verb, resource, params: body, as: :json)
              assert_response_matches_metadata(example.metadata)
            end
          end
        end
        if %i[create replace_token update].include?(act)
          response '422', 'Invalid token, name or grant' do
            it 'rejects invalid input', :requires_transactions do |example|
              sign_in admin
              invalid = act == :update ? { grants: [{ shop_id: shop.id.to_s, whole_shop: false, tool_ids: [] }] } : { token: 'short' }
              public_send(verb, resource, params: body.merge(invalid), as: :json)
              assert_response_matches_metadata(example.metadata)
            end
          end
        end
        unless suffix.empty?
          response '409', 'Station changed since opening the dialog' do
            it 'preserves the current revision', :requires_transactions do |example|
              sign_in admin
              public_send(verb, resource, params: body.merge(revision: 0), as: :json)
              assert_response_matches_metadata(example.metadata)
              expect(device.reload.revision).to eq(1)
            end
          end
        end
      end
    end
  end
  it 'rejects a tool from a different shop even if both shops have a tool with that name', :requires_transactions do
    sign_in admin
    other = create(:tool, name: tool.name, shop: create(:shop))
    patch "/api/admin/welcomepi_stations/#{device.id}", params: { revision: 1,
      grants: [grant.merge(tool_ids: [other.id.to_s])] }, as: :json
    expect(response).to have_http_status(:unprocessable_entity)
    expect(device.reload.grants).to eq([])
  end

  it 'enforces unique station names and tokens', :requires_transactions do
    sign_in admin
    WelcomepiStation.create_indexes
    device
    [{ name: device.name.upcase, token: secret }, { name: 'Other station', token: '1' * 64 }].each do |attributes|
      post '/api/admin/welcomepi_stations', params: attributes, as: :json
      expect(response).to have_http_status(:unprocessable_entity)
    end
    expect(WelcomepiStation.count).to eq(1)
  end

  it 'rolls back station changes when the audit write fails', :requires_transactions do
    sign_in admin
    allow(Service::AuditLogger).to receive(:log).and_return(nil)
    delete "/api/admin/welcomepi_stations/#{device.id}", params: { revision: 1 }, as: :json
    expect(response).to have_http_status(:internal_server_error)
    expect(WelcomepiStation.authenticate('1' * 64)).to be_present
  end

  it 'revokes an already cached station while Redis is unavailable', :requires_transactions do
    sign_in admin
    device
    cached = WelcomepiStation.authenticate('1' * 64)
    expect(cached.configuration).to be_present
    allow(Rails.cache).to receive(:fetch).and_raise(Redis::CannotConnectError)
    expect(cached.configuration).to be_present
    delete "/api/admin/welcomepi_stations/#{device.id}", params: { revision: 1 }, as: :json
    expect(response).to have_http_status(:no_content)
    expect(Rails.cache).not_to receive(:fetch)
    get '/api/welcomepi/station', headers: { 'Authorization' => "Bearer #{'1' * 64}" }
    expect(response).to have_http_status(:unauthorized)
  end
end
