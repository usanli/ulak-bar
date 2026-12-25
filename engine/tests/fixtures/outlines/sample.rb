module Billing
  class Invoice
    def total
      0
    end

    def self.build(attrs)
    end

    def valid?
      true
    end
  end
end

class Billing::Receipt
end
