require 'swagger_helper'

RSpec.describe 'Scoped volunteer claim reviews', type: :request do
  let(:viewer) { create(:member, :current) }
  let(:claimant) { create(:member, :current) }
  let(:shop) { create(:shop) }
  let(:tool) { create(:tool, shop: shop) }
  let(:task) { VolunteerTask.create!(title: 'Clean the drill', description: 'Clear chips', shop_id: shop.id,
    prerequisite_tool_ids: [tool.id.to_s], status: 'pending', created_by_id: claimant.id,
    claimed_at: 2.days.ago, claimed_by_id: claimant.id, completed_at: 1.day.ago) }
  let(:id) { task.id.to_s }
  before do
    sign_in viewer
    task
    allow(Service::SlackConnector).to receive(:send_slack_message)
    allow_any_instance_of(VolunteerTask).to receive(:notify_member_task_released)
  end
  def assign_reviewer
    CheckoutApprover.create!(member: viewer, shop_ids: [shop.id.to_s])
  end

  path '/volunteer/task_reviews' do
    get 'List pending volunteer claims the signed-in member can review' do
      tags 'Volunteer'
      security [sessionAuth: []]
      produces 'application/json'
      parameter name: :task_id, in: :query, required: false, schema: { type: :string }
      response '200', 'Reviewable claims, excluding the viewer’s own work' do
        schema type: :array, items: { type: :object, required: %w[id number title claimant claimToken], properties: {
          id: { type: :string }, number: { type: :integer }, title: { type: :string }, description: { type: :string },
          shop: { type: :string, nullable: true }, tools: { type: :array, items: { type: :string } },
          credits: { type: :number }, claimant: { type: :string, nullable: true },
          claimedAt: { type: :string, nullable: true }, submittedAt: { type: :string, nullable: true }, claimToken: { type: :string }
        } }
        context 'without any review authority' do
          run_test! { |response| expect(response.parsed_body).to be_empty }
        end
        context 'with a whole-shop checkout grant' do
          before { assign_reviewer }
          run_test! { |response| expect(response.parsed_body.sole).to include('id' => id, 'claimant' => claimant.fullname) }
        end
      end
      response '401', 'Sign-in required' do
        before { sign_out viewer }
        run_test!
      end
    end
  end

  path '/volunteer/task_reviews/{id}/decision' do
    parameter name: :id, in: :path, type: :string
    post 'Decide a specific pending volunteer claim' do
      tags 'Volunteer'
      security [sessionAuth: []]
      consumes 'application/json'
      parameter name: :body, in: :body, schema: { type: :object, required: %w[decision claim_token], properties: {
        decision: { type: :string, enum: %w[verify release reject] }, claim_token: { type: :string },
        reason: { type: :string, description: 'Required for release and rejection.' } } }
      let(:body) { { decision: 'release', claim_token: VolunteerClaimReview.token(task.reload), reason: 'Work still outstanding' } }
      response '204', 'Decision saved' do
        before { assign_reviewer }
        run_test! { expect(task.reload.status).to eq('available') }
      end
      response '403', 'Viewer lacks permission for this claim' do
        run_test! { expect(task.reload.status).to eq('pending') }
      end
      response '422', 'Claim changed or decision is invalid' do
        before { assign_reviewer }
        let(:body) { { decision: 'verify', claim_token: 'old submission' } }
        run_test! { expect(task.reload.status).to eq('pending') }
      end
      response '404', 'Task does not exist' do
        let(:id) { BSON::ObjectId.new.to_s }
        run_test!
      end
    end
  end
end
