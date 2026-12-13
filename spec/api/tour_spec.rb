require 'swagger_helper'

RSpec.describe 'Virtual makerspace tour', type: :request do
  let(:shop) { create(:shop, name: 'Workshop', floor_name: '1') }
  let(:location) { create(:location, shop: shop, x_pct: 50, y_pct: 40, icon: 'printer') }
  let(:tool) { create(:tool, shop: shop, name: 'Printer', location_id: location.id, notes: 'Private notes') }
  before { allow(REDIS).to receive(:set).and_return(true) }

  shared_examples 'tour TOTP gate' do
    response '401', 'The current session is awaiting TOTP verification' do
      schema type: :object, required: %w[error], properties: { error: { type: :string } }
      before do
        member = create(:member, password: 'password123', otp_required_for_login: true, otp_secret_encrypted: 'test-secret')
        post '/api/members/sign_in', params: { member: { email: member.email, password: 'password123' } }, as: :json
        expect(response).to have_http_status(:accepted)
      end
      run_test! do |response|
        expect(response.parsed_body).to eq('error' => 'TOTP verification required.')
        expect(response.headers['Cache-Control']).to eq('private, no-store')
      end
    end
  end

  path '/tour' do
    get 'List visible shops, floor geometry and tools on floors 1 and 2' do
      tags 'Public catalog'
      operationId 'getTour'
      security [{}, { sessionAuth: [] }]
      produces 'application/json'
      description 'Open to guests. All viewers receive the same visible map, including unplaced tools. Location names are omitted. Coordinates are percentages of the indicated floor.'
      response '200', 'Tour map' do
        schema type: :object, additionalProperties: false, required: %w[shops locations tools], properties: {
          shops: { type: :array, items: {
            type: :object, additionalProperties: false, required: %w[id name floorName color], properties: {
              id: { type: :string }, name: { type: :string }, floorName: { type: :string, enum: %w[1 2] },
              color: { type: :string, pattern: '^#[0-9a-fA-F]{6}$' }
            }
          } },
          locations: { type: :array, items: {
            type: :object, additionalProperties: false,
            required: %w[id shopId parentId floorName kind xPct yPct shapePoints icon toolIds toolNames], properties: {
              id: { type: :string }, shopId: { type: :string }, parentId: { type: :string, nullable: true },
              floorName: { type: :string, enum: %w[1 2] }, kind: { type: :string }, icon: { type: :string, nullable: true },
              xPct: { type: :number, nullable: true }, yPct: { type: :number, nullable: true },
              shapePoints: { type: :array, nullable: true, items: {
                type: :object, additionalProperties: false, required: %w[x y],
                properties: { x: { type: :number }, y: { type: :number } }
              } },
              toolIds: { type: :array, items: { type: :string } }, toolNames: { type: :array, items: { type: :string } }
            }
          } },
          tools: { type: :array, items: {
            type: :object, additionalProperties: false, required: %w[id name shopId locationId floorName], properties: {
              id: { type: :string }, name: { type: :string }, shopId: { type: :string },
              locationId: { type: :string, nullable: true }, floorName: { type: :string, enum: %w[1 2] }
            }
          } }
        }
        before { tool }
        run_test! do |response|
          expect(response.parsed_body.dig('locations', 0, 'toolIds')).to eq([tool.id.to_s])
          expect(response.parsed_body.dig('tools', 0, 'locationId')).to eq(location.id.to_s)
          expect(response.body).not_to include('Private notes', location.name)
        end
      end
      include_examples 'tour TOTP gate'
    end
  end

  path '/tour/tools/{id}' do
    parameter name: :id, in: :path, type: :string
    let(:id) { tool.id.to_s }

    get 'Get tour details for a visible tool' do
      tags 'Public catalog'
      operationId 'getTourTool'
      security [{}, { sessionAuth: [] }]
      produces 'application/json'
      description 'Guests see available bounty titles and a board link only for unprotected boards. Members see only claimable bounty links, their current checkout status and a request link when needed. Only members with completed Drive provisioning may receive the Drive folder ID. Responses are private and not stored.'
      response '200', 'Tool details for the current viewer' do
        schema type: :object, additionalProperties: false,
          required: %w[id name shopName description requestorAnnotation photoUrl open outOfService shopOutOfService
            reservable prerequisiteNames reservationPrerequisiteNames checkoutTrainingPlanUrl wikiUrl bounties],
          properties: {
            id: { type: :string }, name: { type: :string }, shopName: { type: :string },
            description: { type: :string, nullable: true }, requestorAnnotation: { type: :string, nullable: true },
            photoUrl: { type: :string, nullable: true }, open: { type: :boolean }, outOfService: { type: :boolean },
            shopOutOfService: { type: :boolean }, reservable: { type: :boolean },
            prerequisiteNames: { type: :array, items: { type: :string } },
            reservationPrerequisiteNames: { type: :array, items: { type: :string } },
            checkoutTrainingPlanUrl: { type: :string, nullable: true }, wikiUrl: { type: :string, nullable: true },
            checkedOut: { type: :boolean }, requestCheckoutUrl: { type: :string }, gdriveId: { type: :string },
            bounties: { type: :array, items: {
              type: :object, additionalProperties: false, required: %w[title url],
              properties: { title: { type: :string }, url: { type: :string, nullable: true } }
            } }
          }
        let!(:task) do
          VolunteerTask.create!(shop_id: shop.id, title: 'Replace filament', description: 'Add a spool',
            affected_tool_ids: [tool.id.to_s])
        end
        before { SystemConfig.set('volunteer_bounty_token_enabled', 'false') }
        run_test! do |response|
          expect(response.parsed_body.fetch('bounties')).to eq([{ 'title' => task.title, 'url' => '/volunteer/bounties' }])
          expect(response.parsed_body.keys).not_to include('checkedOut', 'requestCheckoutUrl', 'gdriveId')
          expect(response.headers['Cache-Control']).to eq('private, no-store')
        end

        context 'with a member session' do
          before { sign_in create(:member, :current) }
          run_test! do |response|
            expect(response.parsed_body).to include('checkedOut' => false,
              'requestCheckoutUrl' => "/tools/#{tool.id}/request-checkout",
              'bounties' => [{ 'title' => task.title, 'url' => "/volunteer/tasks/#{task.id}" }])
            expect(response.headers['Cache-Control']).to eq('private, no-store')
          end
        end
      end

      response '404', 'Unknown tool or unavailable on the tour' do
        before { tool.update!(disabled: true) }
        run_test! { |response| expect(response.body).to eq('Not Found') }
      end
      include_examples 'tour TOTP gate'
    end
  end
end
