require 'swagger_helper'

describe 'Admin::Invoices API', type: :request do
  let(:admin) { create(:member, :admin) }
  let(:basic) { create(:member) }
  let(:invoice_option) { create(:invoice_option) }
  let(:invoices) { create_list(:invoice, 3) }
  path '/admin/invoices' do
    get 'Gets a list of invoices' do
      tags 'Invoices'
      operationId "adminListInvoices"
      description 'For admins and Board members filtering by memberId, omitted dates cover the start of 181 days ago through today in Eastern time. Either explicit bound overrides the default range.'
      consumes 'application/json'
      parameter name: :pageNum, in: :query, type: :number, required: false
      parameter name: :orderBy, in: :query, type: :string, required: false
      parameter name: :order, in: :query, type: :string, required: false
      parameter name: :search, in: :query, type: :string, required: false
      parameter name: :startDate, in: :query, type: :string, required: false, description: 'Inclusive invoice creation start, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :endDate, in: :query, type: :string, required: false, description: 'Inclusive invoice creation end, Eastern YYYY-MM-DD or timestamp.'
      parameter name: :orphaned, in: :query, type: :boolean, required: false

      parameter name: :settled, in: :query, type: :boolean, required: false,
        description: 'Includes confirmed cash/check receipts held until first-fob issuance as paid. Unsettled gift purchases appear only in Gift Certificates.'
      parameter name: :pastDue, in: :query, type: :boolean, required: false,
        description: 'Confirmed cash/check receipts held until first-fob issuance are not past due.'
      parameter name: :refunded, in: :query, type: :boolean, required: false
      parameter name: :refundRequested, in: :query, type: :boolean, required: false

      parameter name: :planId, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :resourceId, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :memberId, in: :query, schema: { type: :array, items: { type: :string } }, required: false
      parameter name: :resourceClass, in: :query, schema: { type: :array, items: { type: :string } }, required: false

      response '200', 'invoices found' do
        before { sign_in admin }
        schema type: :array,
            items: { '$ref' => '#/components/schemas/Invoice' }

        context 'without filters' do
          run_test!
        end

        context 'when viewing member dues' do
          let(:memberId) { [basic.id.to_s] }
          around { |example| travel_to(Time.utc(2027, 1, 1, 2)) { example.run } }
          let!(:old) { create(:settled_invoice, member: basic, created_at: Time.utc(2026, 7, 3, 3, 59, 59)) }
          let!(:paid) { create(:settled_invoice, member: basic, created_at: Time.utc(2026, 7, 3, 4)) }
          let!(:unpaid) { create(:invoice, member: basic) }
          before { create(:invoice) }

          context 'with default dates' do
            run_test! do |res|
              expect(res.parsed_body.pluck('id')).to contain_exactly(paid.id.to_s, unpaid.id.to_s)
              expect(res.headers['total-items']).to eq(2)
            end
          end

          context 'with older dates and a paid status filter' do
            let(:startDate) { '2026-07-02' }
            let(:endDate) { '2026-07-02' }
            let(:settled) { true }
            run_test! { |res| expect(res.parsed_body.pluck('id')).to eq([old.id.to_s]) }
          end

          context 'with only an end date' do
            let(:endDate) { '2026-07-02' }
            run_test! { |res| expect(res.parsed_body.pluck('id')).to eq([old.id.to_s]) }
          end
        end

        context 'with a gift purchase' do
          let(:buyer) { basic }
          before do
            [nil, Time.current].each_with_index do |at, index|
              Invoice.create!(member: buyer, issuing_gift: true, resource_class: 'gift_certificate',
                name: 'Gift Certificate', description: '1 month membership gift',
                amount: 65, quantity: 1, due_date: Time.current, resource_id: (1001 + index).to_s, settled_at: at)
            end
          end
          run_test! { |res| expect(res.parsed_body.pluck('giftCertificateId')).to eq([1002]) }
        end

        context 'with a confirmed cash/check receipt held until the first fob', requires_transactions: true do
          let(:settled) { true }
          let(:pastDue) { false }
          let!(:receipt) do
            create(:invoice, member: basic, resource_id: basic.id.to_s, resource_class: 'member',
              plan_id: nil, due_date: 1.day.ago).tap(&:submit_for_settlement)
          end

          run_test! do |response|
            row = JSON.parse(response.body).find { |invoice| invoice['id'] == receipt.id.to_s }
            expect(row).to include('settled' => true, 'pastDue' => false)
            expect(receipt.reload.settled_at).to be_nil
          end
        end
      end

      response '422', 'Invalid or reversed billing dates' do
        before { sign_in admin }
        let(:startDate) { '2026-02-30' }
        run_test!
      end

      response '403', 'User unauthorized' do
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        run_test!
      end

      response '401', 'User unauthenticated' do
        schema '$ref' => '#/components/schemas/error'
        run_test!
      end
    end

    post 'Creates an invoice' do
      tags 'Invoices'
      operationId "adminCreateInvoices"
      consumes 'application/json'
      parameter name: :createInvoiceDetails, in: :body, schema: {
        title: :createInvoiceDetails, 
        type: :object,
        properties: {
          id: { type: :string },
          memberId: { type: :string },
          resourceId: { type: :string },
          discountId: { type: :string },
        },
        required: [:id, :memberId, :resourceId]
      }, required: true
      
      response '200', 'invoice created' do
        before { sign_in admin }

        schema '$ref' => '#/components/schemas/Invoice'

        let(:createInvoiceDetails) {{
          id: invoice_option.id,
          memberId: basic.id,
          resourceId: basic.id,
        }}

        run_test!
      end

      response '403', 'User unauthorized' do
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:createInvoiceDetails) {{
          id: invoice_option.id,
          memberId: basic.id,
          resourceId: basic.id,
        }}
        run_test!
      end

      response '401', 'User unauthenticated' do
        schema '$ref' => '#/components/schemas/error'
        let(:createInvoiceDetails) {{
          id: invoice_option.id,
          memberId: basic.id,
          resourceId: basic.id,
        }}
        run_test!
      end

      response '422', 'missing parameter' do
        before { sign_in admin }
        schema '$ref' => '#/components/schemas/error'
        let(:createInvoiceDetails) {{
          memberId: basic.id,
          resourceId: basic.id,
        }}
        run_test!
      end

      response '404', 'member not found' do
        before { sign_in admin }
        schema '$ref' => '#/components/schemas/error'
        let(:createInvoiceDetails) {{
          id: invoice_option.id,
          memberId: "invalid",
          resourceId: basic.id,
        }}
        run_test!
      end

      response '404', 'invoice option not found' do
        before { sign_in admin }
        schema '$ref' => '#/components/schemas/error'
        let(:createInvoiceDetails) {{
          id: "invalid",
          memberId: basic.id,
          resourceId: basic.id,
        }}
        run_test!
      end
    end
  end

  path "/admin/invoices/{id}" do
    put 'Updates an invoice' do
      tags 'Invoices'
      operationId "adminUpdateInvoice"
      consumes 'application/json'
      parameter name: :id, in: :path, type: :string

      parameter name: :updateInvoiceDetails, in: :body, schema: {
        title: :updateInvoiceDetails,
        type: :object,
        properties: {
          settled: { type: :boolean }
        }
      }, required: true

      response '200', 'invoice updated', requires_transactions: true do
        before { sign_in admin }

        schema '$ref' => '#/components/schemas/Invoice'

        let(:updateInvoiceDetails) {{
          settled: true
        }}
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '403', 'User unauthorized' do
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:updateInvoiceDetails) {{
          settled: true
        }}
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '401', 'User unauthenticated' do
        schema '$ref' => '#/components/schemas/error'
        let(:updateInvoiceDetails) {{
          settled: true
        }}
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '404', 'Invoice not found' do
        before { sign_in admin }
        schema '$ref' => '#/components/schemas/error'
        let(:updateInvoiceDetails) {{
          settled: true
        }}
        let(:id) { 'invalid' }
        run_test!
      end
    end

    delete 'Deletes an invoice' do
      tags 'Invoices'
      operationId "adminDeleteInvoice"
      parameter name: :id, in: :path, type: :string

      response '204', 'invoice deleted' do
        before { sign_in admin }
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '403', 'User unauthorized' do
        before { sign_in basic }
        schema '$ref' => '#/components/schemas/error'
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '401', 'User unauthenticated' do
        schema '$ref' => '#/components/schemas/error'
        let(:id) { create(:invoice).id }
        run_test!
      end

      response '404', 'Invoice not found' do
        before { sign_in admin }
        schema '$ref' => '#/components/schemas/error'
        let(:id) { 'invalid' }
        run_test!
      end
    end
  end
end
