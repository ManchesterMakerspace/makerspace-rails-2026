require 'swagger_helper'

RSpec.describe 'WelcomePi display feeds', type: :request do
  include ReservationReadMeasurement

  let(:secret) { 'd' * 64 }
  let!(:station) { WelcomepiStation.create!(name: 'Display', token_digest: Digest::SHA256.hexdigest(secret)) }
  let(:bearer) { { 'Authorization' => "Bearer #{secret}" } }
  let(:view) { { view: 'welcomepi' } }

  %w[bounties leaderboard].each do |feed|
    path "/volunteer/#{feed}.json" do
      get "Read the public volunteer #{feed} or the WelcomePi view", operation: { servers: [{ url: '/' }] } do
        tags 'Volunteer'
        produces 'application/json'
        security [{}, { volunteerFeedToken: [] }, { welcomepiBearer: [] }]
        description 'Anonymous when unlocked. When protection is enabled, supply the shared query token or a current station bearer. A station with zero grants has access. Anonymous and shared-token leaderboard views respect the configured public count.'
        parameter name: :view, in: :query, required: false, schema: { type: :string, enum: ['welcomepi'] }
        if feed == 'bounties'
          parameter name: :shop, in: :query, required: false, schema: { type: :string },
            description: 'Case-insensitive substring of the visible shop name.'
        end

        response '200', 'Volunteer feed in requested view' do
          if feed == 'bounties'
            card = {
              task_number: { type: :integer, nullable: true }, title: { type: :string },
              description: { type: :string, nullable: true }, credit_value: { type: :number },
              shop_name: { type: :string, nullable: true }, prerequisite_tools: { type: :array, items: { type: :string } }
            }
            public_task = card.merge(id: { type: :string }, status: { type: :string },
              day_of_week: { type: :integer, nullable: true }, next_available: { type: :string, nullable: true, format: :date },
              claimed_at: { type: :string, nullable: true, format: :'date-time' })
            schema oneOf: [
              { type: :array, items: { type: :object, required: public_task.keys.map(&:to_s), properties: public_task } },
              { type: :object, required: %w[tasks opportunities], additionalProperties: false, properties: {
                tasks: { type: :array, items: { type: :object, required: card.keys.map(&:to_s), additionalProperties: false, properties: card } },
                opportunities: { type: :array, maxItems: 10, items: { type: :object, required: %w[title credit_value],
                  additionalProperties: false, properties: card.slice(:title, :credit_value) } }
              } }
            ]
          else
            schema type: :array, items: { type: :object, required: %w[rank name lifetime_credits], additionalProperties: false,
              properties: { rank: { type: :integer }, name: { type: :string }, lifetime_credits: { type: :number } } }
          end
          it 'serves both views anonymously when unlocked and with either credential when locked' do |example|
            VolunteerTask.create!(title: 'Prepare benches', description: 'Set out clamps')
            VolunteerEvent.create!(title: 'Host an open house', credit_value: 3)
            member = create(:member, :current)
            VolunteerCredit.create!(member_id: member.id, description: 'Helped', credit_value: 1.25, status: 'approved')
            SystemConfig.set('volunteer_bounty_token', 'shared')
            SystemConfig.set('volunteer_bounty_token_enabled', 'false')
            [{}, view].each do |params|
              get "/volunteer/#{feed}.json", params: params
              assert_response_matches_metadata(example.metadata)
              if feed == 'bounties' && params == view
                expect(response.parsed_body.fetch('opportunities').first).to eq('title' => 'Host an open house', 'credit_value' => 3)
              end
            end
            SystemConfig.set('volunteer_bounty_token_enabled', 'true')
            [{}, view].each do |params|
              get "/volunteer/#{feed}.json", params: params, headers: bearer
              assert_response_matches_metadata(example.metadata)
              expect(response.headers['Cache-Control']).to include('no-store')
              get "/volunteer/#{feed}.json", params: params.merge(token: 'shared')
              assert_response_matches_metadata(example.metadata)
            end
          end
        end
        response '403', 'Protected feed with missing or rejected credentials' do
          schema type: :object, required: ['error'], properties: { error: { type: :string } }
          it 'checks authorization on warm hits after rotation and deletion' do |example|
            SystemConfig.set('volunteer_bounty_token_enabled', 'true')
            SystemConfig.set('volunteer_bounty_token', '')
            get "/volunteer/#{feed}.json", params: view, headers: bearer
            expect(response).to have_http_status(:ok)
            rotated = 'b' * 64
            station.update!(token_digest: Digest::SHA256.hexdigest(rotated))
            [{}, bearer].each do |headers|
              get "/volunteer/#{feed}.json", params: view, headers: headers
              assert_response_matches_metadata(example.metadata)
              expect(response.parsed_body).to eq('error' => 'Access denied.')
            end
            station.destroy!
            get "/volunteer/#{feed}.json", headers: { Authorization: "Bearer #{rotated}" }
            assert_response_matches_metadata(example.metadata)
          end
        end
      end
    end
  end

  path '/welcomepi/eventbrite/agenda' do
    get 'List Eventbrite occurrences starting today in Manchester for a kiosk' do
      tags 'Eventbrite'
      security [welcomepiBearer: []]
      produces 'application/json'
      description 'Includes finished occurrences from the current Manchester calendar date. Applies organization, status and visibility filters. Sorted by start time and record ID.'
      response '200', 'Display names and ISO 8601 start times' do
        header 'Cache-Control', schema: { type: :string }, description: 'no-store'
        schema type: :array, items: { type: :object, required: %w[name starts_at], additionalProperties: false,
          properties: { name: { type: :string }, starts_at: { type: :string, format: :'date-time' } } }
        it 'serves the full DST day from warm Redis with the same results as MongoDB' do |example|
          allow(EventbriteIntegration::Configuration).to receive(:organization_ids).and_return(['space'])
          november = Date.new(Time.current.year + 1, 11, 1)
          sunday = november + ((7 - november.wday) % 7)
          start = sunday.in_time_zone('America/New_York').utc
          travel_to(start + 14.hours) do
            finish = start + 25.hours
            make = lambda do |name, time, **attrs|
              EventbriteEvent.create!({ name: name, eventbrite_id: name, organization_id: 'space', listed: true,
                status: 'completed', starts_at: time, ends_at: time + 1.minute }.merge(attrs))
            end
            make.call('Completed', start)
            make.call('Tie one', start)
            make.call('Late', finish - 1.second)
            make.call('Previous', start - 1.second)
            make.call('Tomorrow', finish)
            make.call('Hidden', start, restricted: true)
            make.call('Other', start, organization_id: 'other')
            make.call('Canceled', start, status: 'canceled')
            EventbriteIntegration::EventListCache.rebuild!
            reads = measure_reservation_reads { get '/api/welcomepi/eventbrite/agenda', headers: bearer }
            assert_response_matches_metadata(example.metadata)
            expect(reads[:commands].map(&:last)).not_to include('eventbrite_events')
            expect(response.headers['Cache-Control']).to include('no-store')
            cached = response.parsed_body
            expect(cached.pluck('name')).to eq(['Completed', 'Tie one', 'Late'])
            allow(EventbriteIntegration::EventListCache).to receive(:fetch).and_return(nil)
            get '/api/welcomepi/eventbrite/agenda', headers: bearer
            expect(response.parsed_body).to eq(cached)
            allow(EventbriteIntegration::EventListCache).to receive(:fetch).and_call_original
            travel_to(finish - 2.minutes)
            get '/api/welcomepi/eventbrite/agenda', headers: bearer
            expect(response.parsed_body).to eq(cached)
          end
        end
      end
      response '401', 'Missing, replaced or deleted station token' do
        it 'rejects missing credentials and checks a previously valid bearer again' do |example|
          get '/api/welcomepi/eventbrite/agenda', headers: bearer
          expect(response.parsed_body).to eq([])
          station.destroy!
          [{}, bearer].each do |headers|
            get '/api/welcomepi/eventbrite/agenda', headers: headers
            assert_response_matches_metadata(example.metadata)
            expect(response.headers['Cache-Control']).to include('no-store')
          end
        end
      end
      response '503', 'Agenda source unavailable' do
        it 'signals an unavailable source to the kiosk' do |example|
          allow(EventbriteIntegration::Agenda).to receive(:today).and_raise(Mongo::Error, 'offline')
          get '/api/welcomepi/eventbrite/agenda', headers: bearer
          assert_response_matches_metadata(example.metadata)
        end
      end
    end
  end
end
