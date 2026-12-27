require 'swagger_helper'

RSpec.describe 'Member Home API', type: :request do
  before { allow(REDIS).to receive(:set).and_return(true) }
  path '/home' do
    get 'Gets the current member landing page data' do
      tags 'Members'
      operationId 'getHome'
      security [sessionAuth: []]
      produces 'application/json'
      description 'Requires a member session and completed TOTP challenge. Returns only the current member, confirmed Slack acceptance, up to 10 eligible, in-service safety checkouts (Orientation first), and volunteer opportunities for activeMember members. Up to five eligible weekday-bound tasks matching today in America/New_York appear first, followed by up to five other eligible tasks and future events. Each group sorts by descending credits, then title and ID. All weekday-priority candidates are excluded from the second group. The response is one flat list of at most ten opportunities without duplicates. Volunteer recommendations reuse claim eligibility, exclude reusable tasks already claimed and repeatable/recurring tasks with an in-progress claim, and include only open events dated after today that the member has not joined. Other member statuses receive an empty volunteer list. Does not contact Slack or initiate provisioning. The nested member.slack.url is null; use slack.newMembersChannelUrl, which uses only cached workspace configuration.'

      response '200', 'current member home data' do
        schema type: :object, required: %w[member slack availableCheckouts availableVolunteerOpportunities giftCertificates], properties: {
          giftCertificates: { type: :object, additionalProperties: false, required: %w[canPurchase canRedeem],
            description: 'Actions available to the signed-in member after eligibility and configuration checks.',
            properties: { canPurchase: { type: :boolean }, canRedeem: { type: :boolean } } },
          member: { '$ref' => '#/components/schemas/HomeMember' },
          memberOrientationUrl: { type: :string, nullable: true, format: :uri },
          slack: {
            type: :object, required: %w[accepted newMembersChannelUrl], properties: {
              accepted: { type: :boolean },
              newMembersChannelUrl: { type: :string, nullable: true, format: :uri }
            }
          },
          availableVolunteerOpportunities: {
            type: :array, maxItems: 10, items: {
              type: :object, additionalProperties: false,
              required: %w[id kind title description creditValue shopName eventDate], properties: {
                id: { type: :string }, kind: { type: :string, enum: %w[task event] },
                title: { type: :string }, description: { type: :string, nullable: true },
                creditValue: { type: :number }, shopName: { type: :string, nullable: true },
                eventDate: { type: :string, format: :date, nullable: true }
              }
            }
          },
          availableCheckouts: {
            type: :array, maxItems: 10, items: {
              type: :object, required: %w[id name shopName requestorAnnotation], properties: {
                id: { type: :string }, name: { type: :string }, shopName: { type: :string },
                requestorAnnotation: { type: :string, nullable: true }
              }
            }
          }
        }
        let(:member) { create(:member, status: 'pending', expirationTime: nil) }
        let!(:orientation) { create(:tool, name: 'Orientation', allow_pending: true, requestor_annotation: 'Bring ID') }
        before do
          SystemConfig.set('member_orientation_url', 'https://example.org/start')
          sign_in member
        end
        run_test! do |response|
          expect(response.parsed_body.fetch('memberOrientationUrl')).to eq('https://example.org/start')
          expect(response.parsed_body.dig('member', 'id')).to eq(member.id.to_s)
          expect(response.parsed_body.fetch('availableCheckouts').first).to include('id' => orientation.id.to_s, 'requestorAnnotation' => 'Bring ID')
          expect(response.headers['Cache-Control']).to eq('private, no-store')
        end

        context 'an active board member opening their own Home' do
          let(:member) { create(:member, :current, role: 'board_member') }
          run_test!
        end

        context 'an active member with volunteer opportunities' do
          let(:member) { create(:member, :current) }
          let!(:task) { VolunteerTask.create!(title: 'Clean the shop', description: 'Put tools away', status: 'repeatable') }
          let!(:volunteer_event) { VolunteerEvent.create!(title: 'Open house', event_date: Date.tomorrow) }

          run_test! do |response|
            expect(response.parsed_body.fetch('availableVolunteerOpportunities').pluck('id')).to contain_exactly(task.id.to_s, volunteer_event.id.to_s)
          end
        end

        context 'an active member with weekday tasks and other opportunities' do
          let(:member) { create(:member, :current) }
          let!(:weekday_task) { VolunteerTask.create!(title: 'Today task', description: 'Help today', status: 'reusable',
            day_of_week: VolunteerTask.business_date.wday, credit_value: 0.5) }
          let!(:other_task) { VolunteerTask.create!(title: 'Any day task', description: 'Help anytime', credit_value: 2) }
          let!(:volunteer_event) { VolunteerEvent.create!(title: 'Event', event_date: VolunteerTask.business_date + 1.day, credit_value: 1) }

          run_test! do |response|
            opportunities = response.parsed_body.fetch('availableVolunteerOpportunities')
            expect(opportunities.pluck('id')).to eq([weekday_task, other_task, volunteer_event].map { |row| row.id.to_s })
            expect(opportunities.pluck('id').uniq.length).to eq(opportunities.length)
          end
        end

        context 'a member with populated integration, subscription and access fields' do
          let(:member) { create(:member, :current) }
          let!(:card) { create(:card, member: member, defer_assignment_effects: true) }
          let!(:event) { MailtrapEvent.create!(member_id: member.id, email: member.email, status: 'delivered', occurred_at: Time.current) }
          before do
            member.set(subscription: true, subscription_id: 'subscription123', customer_id: 'customer123',
              firebase_uid: 'firebase123', address_unit: 'Unit 2', silence_emails: false, notes: 'Member note',
              otp_required_for_login: true, otp_secret_encrypted: 'test-secret',
              resource_manager_shop_ids: [orientation.shop.id.to_s])
            invoice = build(:invoice, member: member, subscription_id: member.subscription_id, plan_id: 'monthly')
            Invoice.collection.insert_one(invoice.attributes)
            SlackUser.create!(member: member, slack_id: 'U123', slack_email: member.email, real_name: 'Slack Member')
            CheckoutApprover.create!(member: member, shop_ids: [orientation.shop.id.to_s], tool_ids: [orientation.id.to_s])
            expect(Service::SlackConnector).not_to receive(:client)
          end

          run_test! do |response|
            data = response.parsed_body.fetch('member')
            expect(data).to include('subscriptionPlanId' => 'monthly', 'totpEnabled' => true,
              'cardId' => card.id.to_s, 'firebaseUid' => 'firebase123', 'isCheckoutApprover' => true)
            expect(data.fetch('slack')).to eq('slackId' => 'U123', 'name' => 'Slack Member', 'url' => nil)
            expect(data.fetch('mailtrap')).to include('id' => event.id.to_s, 'status' => 'delivered', 'value' => 'delivered')
            expect(data.fetch('address')).to include('unit' => 'Unit 2')
          end
        end

        %w[primary secondary].each do |household_role|
          context "a #{household_role} household member" do
            let(:primary) { create(:member, :current) }
            let(:member) { household_role == 'primary' ? primary : create(:member, :current) }
            before do
              member.set(groupName: primary.id.to_s)
              create(:group, member: primary, groupName: primary.id.to_s, groupRep: primary.fullname)
            end

            run_test! do |response|
              data = response.parsed_body.fetch('member')
              expect(data.fetch('householdRole')).to eq(household_role)
              expect(data.fetch('household')).to include('groupName' => primary.id.to_s,
                'role' => household_role, 'primaryMemberName' => primary.fullname)
            end
          end
        end

        context 'an earned member' do
          let!(:earned_membership) { create(:earned_membership, member: member) }

          run_test! do |response|
            expect(response.parsed_body.fetch('member')).to include(
              'earnedMembershipId' => earned_membership.id.to_s, 'earnedMembershipActive' => true
            )
          end
        end
      end

      response '401', 'member authentication or TOTP challenge required' do
        schema '$ref' => '#/components/schemas/HomeUnauthorized'
        run_test! do |response|
          expect(response.parsed_body).to include('status' => 401, 'error' => 'unauthorized')
          expect(response.headers['Cache-Control']).to eq('private, no-store')
        end

        context 'a session awaiting TOTP verification' do
          let(:member) { create(:member, password: 'password123', otp_required_for_login: true, otp_secret_encrypted: 'test-secret') }
          before do
            post '/api/members/sign_in', params: { member: { email: member.email, password: 'password123' } }, as: :json
            expect(response).to have_http_status(:accepted)
          end

          run_test! do |response|
            expect(response.parsed_body).to eq('error' => 'TOTP verification required.')
            expect(response.headers['Cache-Control']).to eq('private, no-store')
          end
        end
      end
    end
  end
end
