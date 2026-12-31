require 'swagger_helper'

describe 'Billing::Subscriptions API', type: :request do
  let(:admin) { create(:member, :admin) }
  let(:basic) { create(:member) }
  let(:success_result) { double("success", success?: true )}

  let(:invoice) { create(:invoice, member: basic) }
  let(:subscriptions) { build_list(:subscription, 3, id: invoice.generate_subscription_id) }
  let(:gateway) { double }
  before do 
    create(:permission, member: admin, name: :billing, enabled: true )
    create(:permission, member: basic, name: :billing, enabled: true )
    allow_any_instance_of(Service::BraintreeGateway).to receive(:connect_gateway).and_return(gateway)
  end

  path '/admin/billing/subscriptions' do 
    get 'Lists subscription' do 
      tags 'Subscriptions'
      operationId "adminListSubscriptions"
      description 'A current member subscription ID or customerId defaults to subscriptions created from the start of 181 days ago through today in Eastern time. Either date overrides that range. Unmatched searches return an empty list.'
      parameter name: :startDate, in: :query, type: :string, required: false, description: 'Inclusive creation start, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :endDate, in: :query, type: :string, required: false, description: 'Inclusive creation end, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :search, in: :query, type: :string, required: false, description: 'Subscription ID or member search. A current member subscription ID also finds earlier membership subscriptions on that member’s invoices.'
      parameter name: :planId, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :subscriptionStatus, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :customerId, in: :query, type: :string, required: false

      response '200', 'subscription found' do 
        before do 
          sign_in admin
          allow(BraintreeService::Subscription).to receive(:get_subscriptions).with(gateway, anything).and_return(subscriptions)
        end

        schema type: :array,
            items: { '$ref' => '#/components/schemas/Subscription' }

        context 'without filters' do
          run_test!
        end

        context 'from Manage Subscription' do
          let(:search) { 'sub_target_123' }
          let(:query) { Braintree::SubscriptionSearch.new }
          around { |example| travel_to(Time.utc(2027, 1, 1, 2)) { example.run } }
          before do
            basic.set(subscription_id: search)
            invoice.set(subscription_id: 'sub_previous')
            create(:invoice, subscription_id: 'unrelated')
            allow(BraintreeService::Subscription).to receive(:get_subscriptions) do |_, filters|
              filters.call(query)
              []
            end
          end

          context 'with default dates' do
            run_test! do
              expect(query.to_hash[:ids]).to contain_exactly(search, 'sub_previous')
              expect(query.to_hash[:created_at]).to eq(min: Time.utc(2026, 7, 3, 4),
                max: Time.utc(2027, 1, 1, 4).end_of_hour)
            end
          end

          context 'with an explicit older day spanning the fall time change' do
            let(:startDate) { '2025-11-02' }
            let(:endDate) { startDate }
            run_test! do
              expect(query.to_hash[:created_at]).to eq(min: Time.utc(2025, 11, 2, 4),
                max: Time.utc(2025, 11, 3, 4).end_of_hour)
            end
          end
        end

        context 'when the member link no longer matches' do
          let(:search) { 'missing_subscription' }
          before { expect(BraintreeService::Subscription).not_to receive(:get_subscriptions) }
          run_test! { |res| expect(res.parsed_body).to eq([]) }
        end
      end

      response '422', 'Invalid or reversed billing dates' do
        before { sign_in admin }
        let(:startDate) { '2026-04-02' }
        let(:endDate) { '2026-04-01' }
        run_test!
      end

      response '401', 'User not authenticated' do 
        schema '$ref' => '#/components/schemas/error'
        run_test!
      end

      response '403', 'User not authorized' do 
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        run_test!
      end
    end
  end

  path '/admin/billing/subscriptions/{id}' do
    delete 'Cancels a subscription' do 
      let(:subscription) { build(:subscription, id: "foo") }
      before do 
        allow(BraintreeService::Subscription).to receive(:get_subscription).with(gateway, subscription.id).and_return(subscription)
        allow(BraintreeService::Subscription).to receive(:cancel).with(gateway, subscription.id).and_return(success_result)
      end

      tags 'Subscriptions'
      operationId "adminCancelSubscription"
      parameter name: :id, in: :path, type: :string

      response '204', 'refund requested' do
        before { sign_in admin }

        let(:id) { subscription.id }
        run_test!
      end

      response '401', 'User not authenticated' do 
        schema '$ref' => '#/components/schemas/error'
        let(:id) { subscription.id }
        run_test!
      end

      response '403', 'User not authorized' do 
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:id) { subscription.id }
        run_test!
      end
    end
  end

  describe '#construct_query' do
    let(:controller) { Admin::Billing::SubscriptionsController.new }

    it 'narrows results to the matching member when search matches a Member' do
      create(:member, subscription_id: 'sub_target_123')
      allow(controller).to receive(:subscription_query_params)
        .and_return({ search: 'sub_target_123' })

      search = Braintree::SubscriptionSearch.new
      controller.send(:construct_query).call(search)
      expect(search.to_hash[:ids]).to eq(['sub_target_123'])
    end

    it 'does not silently return an unfiltered query when the initial Member lookup is empty' do
      # Regression for the ||= bug: Mongoid::Criteria is never nil even when
      # it matches zero records, so `resources ||= Rental.where(...)` could
      # never reassign and the search filter was silently dropped entirely,
      # returning every subscription instead of narrowing to a match.
      rental = create(:rental, subscription_id: 'sub_rental_456')
      allow(controller).to receive(:subscription_query_params)
        .and_return({ search: 'sub_rental_456' })

      search = double('search')
      ids    = double('ids')
      allow(search).to receive(:ids).and_return(ids)
      expect(ids).to receive(:in).with(['sub_rental_456'])

      controller.send(:construct_query).call(search)
    end
  end
end
