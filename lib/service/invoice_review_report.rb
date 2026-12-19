module Service
  class InvoiceReviewReport
    def lines
      invoices = Analytics::Invoices
      report = [
        "*Weekly Invoice Review*",
        "",
        "*Last 7 days*",
        weekly_line("Created", invoices.query_created(1.week)),
        weekly_line("Settled", invoices.query_earned(1.week))
      ]

      past_due = amounts_by_member(invoices.query_past_due)
      pending = amounts_by_member(invoices.query_settlement_pending)
      refunds = amounts_by_member(invoices.query_refunds_pending)
      names = member_names((past_due.keys | pending.keys | refunds.keys).compact)

      report.concat(issue_lines("Past due", past_due, names))
      report.concat(issue_lines("Paid, awaiting settlement", pending, names)) if pending.any?
      report.concat(issue_lines("Refund requests awaiting response", refunds, names)) if refunds.any?
      report
    end

    private

    def weekly_line(label, invoices)
      amounts = invoices.pluck(:amount)
      total = amounts.sum { |amount| decimal_amount(amount) }
      "#{label} · #{invoice_count(amounts.size)} · *#{currency(total)}*"
    end

    def amounts_by_member(invoices)
      invoices.pluck(:member_id, :amount).each_with_object({}) do |(id, amount), groups|
        (groups[id] ||= []) << decimal_amount(amount)
      end
    end

    # Match invoice analytics for older invoices with a missing amount.
    def decimal_amount(amount)
      amount.nil? ? 0 : BigDecimal(amount.to_s)
    end

    def member_names(ids)
      return {} if ids.empty?

      Member.in(id: ids).pluck(:_id, :firstname, :lastname).to_h do |id, first, last|
        [id, "#{first} #{last}".squish]
      end
    end

    def issue_lines(title, groups, names)
      subtotals = groups.transform_values(&:sum)
      count = groups.values.sum(&:size)
      lines = ["", "*#{title} · #{invoice_count(count)} · #{currency(subtotals.values.sum)}*"]

      known, deleted = groups.keys.compact.partition { |id| names.key?(id) }
      known.sort_by { |id| [-subtotals[id], names[id].downcase, id.to_s] }.each do |id|
        lines << member_line(member_link(id, names[id]), groups[id].size, subtotals[id])
      end
      lines << member_line("No member ID", groups[nil].size, subtotals[nil]) if groups.key?(nil)
      if deleted.any?
        label = "#{deleted.size} deleted #{'member'.pluralize(deleted.size)}"
        lines << member_line(label, deleted.sum { |id| groups[id].size }, deleted.sum { |id| subtotals[id] })
      end
      lines
    end

    def member_link(id, name)
      escaped = name.gsub('&', '&amp;').gsub('<', '&lt;').gsub('>', '&gt;')
      "<#{Rails.configuration.x.app_base_url}/members/#{id}|#{escaped}>"
    end

    def member_line(label, count, total)
      "• #{label} · #{invoice_count(count)} · #{currency(total)}"
    end

    def invoice_count(count)
      "#{count} #{'invoice'.pluralize(count)}"
    end

    def currency(amount)
      ActiveSupport::NumberHelper.number_to_currency(amount, locale: :en, precision: 2)
    end
  end
end
