require 'swagger_helper'

RSpec.describe 'WelcomePi directory synchronization', type: :request do
  let(:secret) { 'd' * 64 }
  let(:headers) { { 'Authorization' => "Bearer #{secret}" } }
  let(:database) { Mongoid.default_client.database }
  let(:generation) { 'g1' }
  let(:stamp) { [Time.current.to_i, 7] }
  let(:key) { BSON::ObjectId.new }
  let(:params_for_page) { { generation: generation, after: 0, target: 1 } }
  before do
    WelcomepiStation.create!(name: 'Directory test', token_digest: Digest::SHA256.hexdigest(secret))
    database[:welcomepi_directory_head].insert_one(_id: 'directory', generation: generation, revision: 2, snapshotTime: stamp)
    database[:welcomepi_directory_changes].insert_one(generation: generation, revision: 1,
      collection: 'cards', id: key, deleted: true, expiresAt: 7.days.from_now)
  end

  it 'pages to the original target while the head advances' do
    journal = database[:welcomepi_directory_changes]
    journal.insert_many((2..102).map { |n| { generation: generation, revision: n,
      collection: 'members', id: n, deleted: false, expiresAt: 7.days.from_now } })
    metadata = database[:welcomepi_directory_head].find(_id: 'directory')
    metadata.update_one('$set' => { revision: 101 })
    get '/api/welcomepi/directory/changes', params: params_for_page.merge(target: 101), headers: headers
    expect(response).to have_http_status(:ok)
    expect(response.parsed_body.values_at('target', 'after')).to eq([101, 100])
    expect(response.parsed_body.fetch('changes').size).to eq(100)
    metadata.update_one('$set' => { revision: 102 })
    get '/api/welcomepi/directory/changes', params: params_for_page.merge(after: 100, target: 101), headers: headers
    expect(response.parsed_body.fetch('changes').pluck('id')).to eq([101])
  end

  %w[head changes].each do |action|
    path "/welcomepi/directory/#{action}" do
      get "Read WelcomePi directory #{action}" do
        tags 'WelcomePi'
        produces 'application/json'
        parameter name: :Authorization, in: :header, type: :string, required: true, description: 'Station bearer token'
        if action == 'changes'
          parameter name: :generation, in: :query, type: :string, required: true
          parameter name: :after, in: :query, type: :integer, required: true, description: 'Exclusive revision cursor'
          parameter name: :target, in: :query, type: :integer, required: true, description: 'Inclusive revision from the initial head'
        end
        response '200', 'Verified directory metadata' do
          if action == 'head'
            schema type: :object, required: %w[generation revision snapshotTime], properties: {
              generation: { type: :string }, revision: { type: :integer },
              snapshotTime: { type: :array, minItems: 2, maxItems: 2, items: { type: :integer },
                description: 'MongoDB cluster timestamp [seconds, increment]' }
            }
          else
            schema type: :object, required: %w[generation target after changes], properties: {
              generation: { type: :string }, target: { type: :integer }, after: { type: :integer },
              changes: { type: :array, maxItems: 100, items: { type: :object, required: %w[collection id deleted],
                properties: { collection: { type: :string, enum: %w[members cards] }, deleted: { type: :boolean },
                  id: { oneOf: [{ type: :string }, { type: :integer }, { type: :object, required: ['$oid'],
                    properties: { '$oid' => { type: :string } } }] } } } }
            }
          end
          it 'returns the fixed target and projected metadata', :aggregate_failures do |example|
            get "/api/welcomepi/directory/#{action}", params: params_for_page, headers: headers
            assert_response_matches_metadata(example.metadata)
            expect(response.headers['Cache-Control']).to include('no-store')
            expected = if action == 'head'
              { 'generation' => generation, 'revision' => 2, 'snapshotTime' => stamp }
            else
              { 'generation' => generation, 'target' => 1, 'after' => 1,
                'changes' => [{ 'collection' => 'cards', 'id' => { '$oid' => key.to_s }, 'deleted' => true }] }
            end
            expect(response.parsed_body).to eq(expected)
          end
        end
        response '401', 'Missing or rejected bearer credential' do
          it 'requires a current station token' do |example|
            [nil, "Bearer #{'e' * 64}"].each do |auth|
              get "/api/welcomepi/directory/#{action}", params: params_for_page, headers: { 'Authorization' => auth }.compact
              assert_response_matches_metadata(example.metadata)
            end
          end
        end
        response '503', 'Source freshness cannot be verified' do
          it 'refuses stale or invalid checkpoints' do |example|
            metadata = database[:welcomepi_directory_head].find(_id: 'directory')
            [{ snapshotTime: [2.minutes.ago.to_i, 1] }, { revision: -1 }, { generation: '' }].each do |invalid|
              metadata.update_one('$set' => { snapshotTime: stamp, revision: 2, generation: generation }.merge(invalid))
              get "/api/welcomepi/directory/#{action}", params: params_for_page, headers: headers
              assert_response_matches_metadata(example.metadata)
            end
          end
        end
        if action == 'changes'
          response '400', 'Missing or invalid revision range' do
            it 'rejects targets beyond the head' do |example|
              get '/api/welcomepi/directory/changes', params: params_for_page.merge(target: 3), headers: headers
              assert_response_matches_metadata(example.metadata)
            end
          end
          response '410', 'Generation changed or the requested journal interval expired' do
            it 'rejects a missing revision and an old generation' do |example|
              [{ target: 2 }, { generation: 'old' }].each do |change|
                get '/api/welcomepi/directory/changes', params: params_for_page.merge(change), headers: headers
                assert_response_matches_metadata(example.metadata)
              end
            end
          end
        end
      end
    end
  end
end
