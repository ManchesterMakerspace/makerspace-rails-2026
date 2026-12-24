require 'swagger_helper'

describe 'Analytics API', type: :request do
  let(:admin) { create(:member, :admin) }

  path '/admin/analytics/active_fobs' do
    get 'Active fobs by reason and Eastern expiration date for admins and board members' do
      tags 'Analytics'
      operationId 'adminActiveFobs'
      produces 'application/json'
      response '200', 'Current fob snapshot' do
        before { sign_in admin }
        schema type: :object, required: %w[asOf total dates reasons], properties: {
          asOf: { type: :string, format: 'date-time' }, total: { type: :integer },
          dates: { type: :array, items: { type: :object, required: %w[date activeMember nonMember],
            properties: { date: { type: :string, format: :date }, activeMember: { type: :integer }, nonMember: { type: :integer } } } },
          reasons: { type: :array, items: { type: :object, required: %w[reason count estimated],
            properties: {
              reason: { type: :string, description: 'Payment reasons are subscription, braintree_prepaid (one-time Braintree), cash_check (offline payment) and gift_certificate.' },
              count: { type: :integer }, estimated: { type: :integer }
            } } }
        }
        run_test!
      end
      response '401', 'Sign in required' do
        run_test!
      end
      response '403', 'Admin or board required' do
        before { sign_in create(:member) }
        run_test!
      end
    end
  end

  path '/admin/analytics' do
    get 'Lists analytic counts' do
      tags 'Analytics'
      operationId "adminListAnalytics"


      response '200', 'analytics read' do
        before { sign_in admin }

        schema type: :object,
          properties: {
            totalMembers: { type: :number },
            newMembers: { type: :number },
            lostMembers: { type: :number },
            subscribedMembers: { type: :number },
            pastDueInvoices: { type: :number },
            refundsPending: { type: :number },
          }

        let(:rentals) { create_list(:rental) }
        let(:members) { create_list(:member) }
        let(:invoices) { create_list(:invoice) }
        run_test!
      end
    end
  end


  path '/admin/analytics/volunteer_summary' do
    get 'Summarizes volunteer activity' do
      tags 'Analytics'
      operationId 'adminVolunteerSummary'
      produces 'application/json'
      parameter name: :year, in: :query, type: :integer, required: false,
        description: 'UTC calendar year applied to approved credits and completed tasks, matching UTC month grouping; pending credit count remains global'

      response '200', 'volunteer summary read' do
        before do
          sign_in admin
          VolunteerCredit.collection.insert_many([
            { member_id: admin.id, status: 'approved', credit_value: 2.0, created_at: Time.utc(2024, 12, 31, 23, 59, 59) },
            { member_id: admin.id, status: 'approved', credit_value: 4.0, created_at: Time.utc(2025, 1, 1) }
          ])
        end
        let(:year) { 2024 }

        schema type: :object,
          required: %w[credits_by_month tasks_by_month top_volunteers total_credits total_credit_value pending_credits],
          properties: {
            credits_by_month: {
              type: :array,
              items: {
                type: :object,
                required: %w[month count total_value],
                properties: {
                  month: { type: :string, pattern: '^\\d{4}-\\d{2}$' },
                  count: { type: :integer },
                  total_value: { type: :number }
                }
              }
            },
            tasks_by_month: {
              type: :array,
              items: {
                type: :object,
                required: %w[month count],
                properties: {
                  month: { type: :string, pattern: '^\\d{4}-\\d{2}$' },
                  count: { type: :integer }
                }
              }
            },
            top_volunteers: {
              type: :array,
              maxItems: 10,
              items: {
                type: :object,
                required: %w[name credits value],
                properties: {
                  name: { type: :string },
                  credits: { type: :integer },
                  value: { type: :number }
                }
              }
            },
            total_credits: { type: :integer },
            total_credit_value: { type: :number },
            pending_credits: { type: :integer }
          }

        run_test! do |response|
          expect(JSON.parse(response.body)['credits_by_month']).to eq([
            { 'month' => '2024-12', 'count' => 1, 'total_value' => 2.0 }
          ])
        end
      end

      response '401', 'User unauthenticated' do
        let(:year) { 2024 }
        schema '$ref' => '#/components/schemas/error'
        run_test!
      end
    end
  end
end
