class Admin::Billing::TransactionsController < Admin::BillingController
  include GiftTransactionHistory

  def index
    member = history_member
    history_filters.merge!(BillingHistoryRange.bounds(history_filters, member_scoped: member.present?))
    render_history(member) do |limit|
      ::BraintreeService::Transaction.get_transactions(@gateway, construct_query(member), limit, discount_filter)
    end
  end

  def show
    if GiftRedemption.gift_id?(params[:id])
      gift = GiftRedemption.find(params[:id].upcase)
      raise Error::NotFound.new unless gift
      return render json: GiftTransaction.present(gift)
    end
    transaction = ::BraintreeService::Transaction.get_transaction(@gateway, params[:id])
    render json: transaction, serializer: BraintreeService::TransactionSerializer, adapter: :attributes and return
  end

  def destroy
    reject_gift_refund!
    # Check unresolved orders first. If reconciliation binds the last order
    # between these reads, the lookup below finds the newly bound sale.
    unresolved = GiftCertificate.where(transaction_id: nil, :status.in => %w[pending review]).exists?
    gift = GiftCertificate.find_by(transaction_id: params[:id])
    if gift
      GiftCertificates::Refund.issue!(gift.id, current_member, @gateway)
      return head :no_content
    end
    # A lost sale response may leave the local invoice without a transaction ID.
    if unresolved
      sale = @gateway.transaction.find(params[:id])
      if sale.order_id.present? && BSON::ObjectId.legal?(sale.order_id) &&
          GiftCertificate.where(invoice_id: sale.order_id).exists?
        raise Error::Conflict.new('Reconcile the gift payment before refunding.')
      end
    end
    ::BraintreeService::Transaction.refund(@gateway, params[:id])

    invoice = Invoice.find_by(transaction_id: params[:id])

    ::Service::AuditLogger.log(
      log_type:        'member',
      event_type:      'transaction_refunded',
      resource_type:   invoice ? 'Invoice' : 'Transaction',
      resource_id:     invoice&.id || current_member.id,
      actor:           current_member,
      subject:         invoice&.member,
      after_snapshot:  { transaction_id: params[:id] },
      message_details: invoice ? "Braintree invoice ID: #{invoice.id}, resource class: #{invoice.resource_class} — $#{invoice.amount} — #{invoice.description}" : "No invoice found for transaction #{params[:id]}",
      slack_channel:   ::Service::SlackConnector.logs_channel
    )

    render json: {}, status: 204 and return
  end

  private
  def history_member
    if history_filters.key?(:member_id)
      member = Member.find(history_filters[:member_id]) if BSON::ObjectId.legal?(history_filters[:member_id].to_s)
    elsif history_filters.key?(:customer_id)
      member = Member.find_by(customer_id: history_filters[:customer_id]) if history_filters[:customer_id].present?
    else
      return nil
    end
    member || raise(Error::NotFound.new)
  end

  def construct_query(member)
    Proc.new do |search|
      search.customer_id.is(member.customer_id) if member

      if (transaction_query_params[:end_date] && transaction_query_params[:start_date])
        search.created_at.between(transaction_query_params[:start_date], transaction_query_params[:end_date])
      elsif transaction_query_params[:start_date]
        search.created_at >= transaction_query_params[:start_date]
      elsif transaction_query_params[:end_date]
        search.created_at <= transaction_query_params[:end_date]
      end

      if transaction_query_params[:min_amount] && transaction_query_params[:max_amount]
        search.amount.between(transaction_query_params[:min_amount], transaction_query_params[:max_amount])
      elsif transaction_query_params[:min_amount]
        search.amount >= transaction_query_params[:min_amount]
      elsif transaction_query_params[:max_amount]
        search.amount <= transaction_query_params[:max_amount]
      end

      if transaction_query_params[:refund]
        if transaction_query_params[:type].nil?
          raise ::Error::UnprocessableEntity.new("Type required with refund search")
        else
          search.refund.is(transaction_query_params[:refund])
        end
      end

      search.type.is(transaction_query_params[:type]) unless transaction_query_params[:type].nil?


      unless transaction_query_params[:transaction_status].nil?
        query_array(transaction_query_params[:transaction_status], search.status)
      end
    end
  end

  def transaction_limit
    Integer(transaction_query_params[:limit] || 50).tap do |limit|
      raise ::Error::UnprocessableEntity.new("Limit must be a positive integer") unless limit.positive?
    end
  rescue ArgumentError, TypeError
    raise ::Error::UnprocessableEntity.new("Limit must be a positive integer")
  end

  def discount_filter
    discount_ids = transaction_query_params[:discount_id]
    return unless discount_ids

    ->(transaction) { transaction.discounts.any? { |discount| discount_ids.include?(discount.id) } }
  end
end
