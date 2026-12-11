require 'swagger_helper'

RSpec.describe 'WelcomePi reservation attendance', type: :request do
  row = { type: :object, required: %w[id resource endAt],
    properties: { id: { type: :string }, resource: { type: :string }, endAt: { type: :string, format: 'date-time' } } }
  summary = { type: :object, required: %w[action reservations blocked], properties: {
    action: { type: :string, nullable: true, enum: ['check_in', 'check_out', nil] },
    reservations: { type: :array, items: row },
    blocked: { type: :array, items: { allOf: [row, { type: :object, required: ['reason'], properties: { reason: { type: :string } } }] } }
  } }
  let(:secret) { 'a' * 64 }
  let(:headers) { { 'Authorization' => "Bearer #{secret}" } }
  let(:shop) { create(:shop) }
  let(:owner) { create(:member, status: 'activeMember', expirationTime: 1.day.from_now.to_i * 1000) }
  let(:card) { create(:card, member: owner, uid: '00F0BAC1', validity: 'activeMember') }
  let(:body) { { cardUid: card.uid } }
  let(:booking) { create(:reservation, shop: shop, member: owner, start_at: 10.minutes.ago, end_at: 1.hour.from_now) }
  before do
    WelcomepiStation.create!(name: 'Test bench', token_digest: Digest::SHA256.hexdigest(secret),
      grants: [{ 'shop_id' => shop.id.to_s, 'whole_shop' => true, 'tool_ids' => [] }])
  end

  %w[preview confirm].each do |operation|
    path "/welcomepi/reservations/#{operation}" do
      post "#{operation.capitalize} a station-scoped reservation attendance scan" do
        tags 'Reservations'
        consumes 'application/json'
        produces 'application/json'
        parameter name: :Authorization, in: :header, type: :string, required: true,
          description: 'Bearer credential issued to this station'
        fields = { cardUid: { type: :string } }
        fields[:confirmationToken] = { type: :string } if operation == 'confirm'
        parameter name: :scan, in: :body, schema: { type: :object, required: ['cardUid'] +
          (operation == 'confirm' ? ['confirmationToken'] : []), properties: fields }

        response '200', 'Attendance decision and matching reservations' do
          schema(operation == 'confirm' ? summary : summary.deep_merge(properties: { confirmationToken: { type: :string } }))
          it 'returns the scoped action and resource end times', requires_transactions: operation == 'confirm' do |example|
            booking
            post '/api/welcomepi/reservations/preview', params: body, headers: headers, as: :json
            if operation == 'confirm'
              post '/api/welcomepi/reservations/confirm', headers: headers, as: :json,
                params: body.merge(confirmationToken: response.parsed_body.fetch('confirmationToken'))
              expect(booking.reload.checked_in_at).to be_present
            end
            assert_response_matches_metadata(example.metadata)
            expect(response.parsed_body.fetch('reservations').first.fetch('id')).to eq(booking.id.to_s)
          end
        end
        response '401', 'Unknown station credential' do
          it 'requires station authentication' do |example|
            post "/api/welcomepi/reservations/#{operation}", params: {}, as: :json
            assert_response_matches_metadata(example.metadata)
          end
        end
        response '400', 'Missing scan data' do
          it 'requires the member fob' do |example|
            post "/api/welcomepi/reservations/#{operation}", params: {}, headers: headers, as: :json
            assert_response_matches_metadata(example.metadata)
          end
        end
        response '403', 'Unauthorized scope, fob or confirmation' do
          it 'rejects resources outside the station grant' do |example|
            post "/api/welcomepi/reservations/#{operation}", params: body.merge(shops: ['elsewhere']), headers: headers, as: :json
            assert_response_matches_metadata(example.metadata)
          end
        end
        if operation == 'confirm'
          response '409', 'Reservation changed or busy' do
            it 'rejects a changed booking', requires_transactions: true do |example|
              booking
              post '/api/welcomepi/reservations/preview', params: body, headers: headers, as: :json
              token = response.parsed_body.fetch('confirmationToken')
              booking.set(status: 'cancelled')
              post '/api/welcomepi/reservations/confirm', params: body.merge(confirmationToken: token), headers: headers, as: :json
              assert_response_matches_metadata(example.metadata)
              expect(booking.reload.checked_in_at).to be_nil
            end
          end
        end
      end
    end
  end
  %w[station display].each do |view|
    endpoint = view == 'station' ? '/welcomepi/station' : '/welcomepi/reservations/display'
    verb = view == 'station' ? :get : :post
    path endpoint do
      public_send verb, "Read WelcomePi #{view} reservations" do
        tags 'Reservations'
        produces 'application/json'
        parameter name: :Authorization, in: :header, type: :string, required: true
        if verb == :get
          parameter name: :hours, in: :query, type: :number, required: false, description: 'Display lookahead including the prefetch interval'
        else
          consumes 'application/json'
          parameter name: :display, in: :body, schema: { type: :object, properties: {
            hours: { type: :number }, cardUid: { type: :string, description: 'Limit to the verified fob owner for a personal agenda' } } }
        end
        list = { type: :array, items: { type: :object, required: %w[title owner resources status start end checkedIn inScope],
          properties: %w[title owner resources status start end].index_with { { type: :string } }.merge(
            checkedIn: { type: :boolean }, inScope: { type: :boolean }) } }
        response '200', 'Current and upcoming reservation rows' do
          schema(verb == :get ? { type: :object, required: %w[id revision scope reservations], properties: {
            id: { type: :string }, revision: { type: :integer }, scope: { type: :object, properties: {
              shops: { type: :array, items: { type: :string } }, tools: { type: :object, additionalProperties: { type: :string } } } },
            reservations: list } } : list)
          it 'reads an ongoing booking and applies station and member scope' do |example|
            booking
            create(:reservation, start_at: 1.minute.from_now, end_at: 2.hours.from_now)
            public_send verb, "/api#{endpoint}", params: (verb == :get ? { hours: 8 } : { cardUid: card.uid }), headers: headers, as: :json
            assert_response_matches_metadata(example.metadata)
            rows = verb == :get ? response.parsed_body['reservations'] : response.parsed_body
            expect(rows.pluck('title')).to eq([booking.title])
          end
        end
        response '401', 'Invalid or revoked station token' do
          it 'requires a current token' do |example|
            public_send verb, "/api#{endpoint}", as: :json
            assert_response_matches_metadata(example.metadata)
          end
        end
      end
    end
  end
end
