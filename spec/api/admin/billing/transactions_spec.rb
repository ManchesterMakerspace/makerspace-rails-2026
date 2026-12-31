require 'swagger_helper'

describe 'Billing::Transactions API', type: :request do
  let(:admin) { create(:member, :admin) }
  let(:basic) { create(:member) }
  let(:gateway) { double }
  before do 
    create(:permission, member: admin, name: :billing, enabled: true )
    create(:permission, member: basic, name: :billing, enabled: true )
    allow_any_instance_of(Service::BraintreeGateway).to receive(:connect_gateway).and_return(gateway)
  end

  path '/admin/billing/transactions' do 
    get 'Gets a list of transactions' do 
      tags 'Transactions'
      operationId "adminListTransaction"
      description 'Combines processor transactions with local gift redemptions. Gift status filters are Held and Redeemed. With memberId or customerId and neither date, both sources cover the start of 181 days ago through today in Eastern time.'
      parameter name: :memberId, in: :query, type: :string, required: false, description: 'Scope to this member, including those without a customer ID.'
      parameter name: :startDate, in: :query, type: :string, required: false, description: 'Inclusive creation start, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :endDate, in: :query, type: :string, required: false, description: 'Inclusive creation end, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :refund, in: :query, type: :boolean, required: false
      parameter name: :type, in: :query, type: :string, required: false
      parameter name: :transactionStatus, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :discountId, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :customerId, in: :query, type: :string, required: false
      parameter name: :minAmount, in: :query, type: :number, required: false
      parameter name: :maxAmount, in: :query, type: :number, required: false
      parameter name: :limit, in: :query, schema: { type: :integer, minimum: 1, maximum: 500 }, required: false

      response '200', 'transactions found' do 
        let(:t1) { build(:credit_card_transaction, member_id: basic.id, id: 'cardone1') }
        let(:i1) { create(:invoice, member: basic, transaction_id: t1.id) }
        let(:t2) { build(:credit_card_transaction, member_id: basic.id, id: 'cardtwo2') }
        let(:i2) { create(:invoice, member: basic, transaction_id: t2.id) }
        let(:t3) { build(:paypal_transaction, member_id: basic.id, id: 'paypal03') }
        let(:i3) { create(:invoice, member: basic, transaction_id: t3.id) }
        
        before do 
          [i1, i2, i3]
          transactions = [t1, t2, t3]
          sign_in admin
          allow(BraintreeService::Transaction).to receive(:get_transactions).with(gateway, anything, anything, nil).and_return(transactions)
        end

        schema type: :array,
            items: { '$ref' => '#/components/schemas/Transaction' }

        context 'without filters' do
          run_test!
        end

        context 'with a member scope' do
          let(:memberId) { basic.id.to_s }
          let(:query) { Braintree::TransactionSearch.new }
          around { |example| travel_to(Time.utc(2027, 1, 1, 2)) { example.run } }
          before do
            basic.set(customer_id: 'member_customer')
            allow(BraintreeService::Transaction).to receive(:get_transactions) do |_, filters, *_|
              filters.call(query)
              []
            end
          end

          context 'with default dates' do
            before do
              [Time.utc(2026, 7, 3, 3, 59, 59), Time.utc(2026, 7, 3, 4)].each_with_index do |at, index|
                GiftRedemption.create!(member: basic, actor: admin, id: "GIFT-TEST#{index}", months: 1, created_at: at)
              end
            end
            run_test! do |res|
              expect(res.parsed_body.pluck('id')).to eq(['GIFT-TEST1'])
              expect(query.to_hash).to include(customer_id: { is: 'member_customer' },
                created_at: { min: Time.utc(2026, 7, 3, 4), max: Time.utc(2027, 1, 1, 4).end_of_hour })
            end
          end

          context 'with an explicit start only' do
            let(:startDate) { '2024-01-01' }
            run_test! { expect(query.to_hash[:created_at]).to eq(min: Time.utc(2024, 1, 1, 5)) }
          end
        end
      end

      response '404', 'unknown member for transaction history' do
        before { sign_in admin }
        let(:memberId) { BSON::ObjectId.new.to_s }
        run_test!
      end

      response '422', 'invalid transaction filters' do
        before { sign_in admin }
        let(:limit) { 0 }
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

  path '/admin/billing/transactions/{id}' do
    get 'Gets a transaction' do 
      let(:transaction) { build(:credit_card_transaction, id: "foo") }
      let(:invoice) { create(:invoice, member: basic, transaction_id: transaction.id)}

      tags 'Transactions'
      operationId "adminGetTransaction"
      parameter name: :id, in: :path, type: :string
      response '200', 'gift redemption found' do
        before do
          sign_in admin
          GiftRedemption.create!(id: id, months: 3, member: basic, actor: admin, suffix: 'AB123')
        end
        let(:id) { 'GIFT-AB123' }
        schema '$ref' => '#/components/schemas/Transaction'
        run_test! { expect(response.parsed_body['amount']).to eq('0.00') }
      end

      response '404', 'unknown gift redemption' do
        before { sign_in admin }
        let(:id) { 'GIFT-MISSING' }
        run_test!
      end
      response '200', 'transaction found' do 
        before do 
          invoice
          sign_in admin
          allow(BraintreeService::Transaction).to receive(:get_transaction).with(gateway, transaction.id).and_return(transaction)
        end

        schema '$ref' => '#/components/schemas/Transaction'
        let(:id) { transaction.id }

        run_test!
      end

      response '401', 'User not authenticated' do 
        schema '$ref' => '#/components/schemas/error'
        let(:id) { transaction.id }
        run_test!
      end

      response '403', 'User not authorized' do 
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:id) { transaction.id }
        run_test!
      end
    end

    delete 'Request refund for a transaction' do 
      let(:transaction) { build(:transaction, id: "foo") }
      before do 
        allow(BraintreeService::Transaction).to receive(:refund).with(gateway, transaction.id)
      end

      tags 'Transactions'
      operationId 'adminDeleteTransaction'
      description 'Freeze an unredeemed gift before starting a full refund. Keep uncertain outcomes frozen for review.'
      parameter name: :id, in: :path, type: :string

      response '422', 'gift redemptions cannot be refunded' do
        before { sign_in admin }
        let(:id) { 'GIFT-AB123' }
        run_test!
      end

      response '204', 'refund requested' do
        before { sign_in admin }

        let(:id) { transaction.id }
        run_test!
      end

      response '403', 'User not authorized' do 
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:id) { build(:transaction).id }
        run_test!
      end

      response '401', 'User not authenticated' do 
        schema '$ref' => '#/components/schemas/error'
        let(:id) { build(:transaction).id }
        run_test!
      end
    end
  end
end
