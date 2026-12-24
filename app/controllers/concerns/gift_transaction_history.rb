module GiftTransactionHistory
  private

  # GET query keys can come from either the generated client or the raw
  # table request. Keep gift-only statuses out of the processor search.
  def history_filters
    @history_filters ||= params.transform_keys(&:underscore).permit(
      :start_date, :end_date, :refund, :type, :customer_id, :member_id, :min_amount,
      :max_amount, :limit, discount_id: [], transaction_status: [], payment_method_token: []).tap do |filters|
      filters[:transaction_status] = filters[:transaction_status].map(&:underscore).uniq if filters[:transaction_status]
    end
  end

  def transaction_query_params
    @processor_filters ||= history_filters.dup.tap do |filters|
      if filters[:transaction_status]
        statuses = filters[:transaction_status] - GiftTransaction::STATUSES
        unless (statuses - Braintree::Transaction::Status::All).empty?
          raise Error::UnprocessableEntity.new('Unknown transaction status.')
        end
        filters[:transaction_status] = statuses
      end
    end
  end

  def render_history(member)
    limit = [transaction_limit, BraintreeService::Transaction::MAX_TRANSACTION_LIMIT].min
    only_gifts = history_filters[:transaction_status].present? && transaction_query_params[:transaction_status].blank?
    payments = only_gifts || (member && member.customer_id.blank?) ? [] : yield(limit)
    gifts = GiftTransaction.list(member, history_filters, limit)
    options = { each_serializer: BraintreeService::TransactionSerializer, adapter: :attributes }
    return render_with_total_items(payments, options) if gifts.empty?

    rows = (payments + gifts).sort_by { |row| row.created_at.to_f }.reverse.first(limit)
    serialized = rows.map do |row|
      if row.is_a?(GiftRedemption)
        GiftTransaction.present(row)
      else
        ActiveModelSerializers::SerializableResource.new(row,
          serializer: BraintreeService::TransactionSerializer, adapter: :attributes).as_json
      end
    end
    render_with_total_items(serialized, serializer: nil)
  end

  def reject_gift_refund!
    raise Error::UnprocessableEntity.new('Gift redemptions cannot be refunded.') if GiftRedemption.gift_id?(params[:id])
  end
end
