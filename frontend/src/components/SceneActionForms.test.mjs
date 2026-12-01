import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createRequire } from 'node:module'
import { createServer } from 'vite'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../..', import.meta.url))
const frontendRequire = createRequire(new URL('../../package.json', import.meta.url))
const React = frontendRequire('react')
const { renderToStaticMarkup } = frontendRequire('react-dom/server')
const server = await createServer({ root, configFile: false, appType: 'custom', server: { middlewareMode: true, ws: false } })
after(() => server.close())

const { ShipmentReliefPanel } = await server.ssrLoadModule('/src/components/ShipmentReliefPanel.tsx')
const { InstitutionalCreditPanel } = await server.ssrLoadModule('/src/components/InstitutionalCreditPanel.tsx')

test('shipment relief requires explicit shipment, organization, recipient and quantity choices', () => {
  const html = renderToStaticMarkup(React.createElement(ShipmentReliefPanel, {
    options: [{
      shipment_id: 'shipment-1', depot_name: '北仓', resource_id: 'grain', available_quantity: '5',
      organizations: [{ organization_id: 'organization-1', name: '北境' }],
      recipients: [{ recipient_id: 'person-1', name: '林' }],
    }],
    canPrepareAction: true,
    onPrepareAction() {},
  }))

  assert.match(html, /<option value="" selected="">请选择运单<\/option>/)
  assert.match(html, /<option value="" selected="">请选择组织<\/option>/)
  assert.match(html, /<option value="" selected="">请选择居民<\/option>/)
  assert.match(html, /预览分发/)
  assert.match(html, /<button[^>]*disabled=""[^>]*>预览分发/)
})

test('credit offer and extension forms do not choose a counterparty, currency or signer', () => {
  const lenderId = '12345678-1234-4234-8234-123456789012'
  const borrowerId = '22345678-1234-4234-8234-123456789012'
  const html = renderToStaticMarkup(React.createElement(InstitutionalCreditPanel, {
    credit: {
      snapshot_tick: '10',
      represented_institutions: [
        { organization_id: lenderId, name: '北境', currency_resource_ids: ['silver'], currency_resource_ids_truncated: false },
        { organization_id: borrowerId, name: '南境', currency_resource_ids: ['silver'], currency_resource_ids_truncated: false },
      ],
      represented_institutions_truncated: false,
      visible_credit_counterparties: [{
        represented_organization_id: lenderId, counterparty_organization_id: borrowerId,
        counterparty_name: '南境', shared_currency_resource_ids: ['silver'], shared_currency_resource_ids_truncated: false,
      }],
      visible_credit_counterparties_truncated: false,
      institutional_credit_contracts: [{
        credit_id: '32345678-1234-4234-8234-123456789012', status: 'active', phase: 'repayment_open', revision: '2',
        lender_organization_id: lenderId, borrower_organization_id: borrowerId, currency_resource_id: 'silver',
        principal_minor: '100', total_due_minor: '110', repaid_minor: '0', remaining_total_minor: '110',
        accepted_through_tick: '10', maturity_tick: '20', can_accept: false, can_decline: false,
        can_withdraw: false, can_pay: false,
        extension_options: [
          { organization_id: lenderId, name: '北境' }, { organization_id: borrowerId, name: '南境' },
        ], extension_options_truncated: false, extensions: [], extensions_truncated: false,
      }],
      institutional_credit_contracts_truncated: false,
    },
    projectionLoading: false,
    canPrepareAction: true,
    canPrepareQuery: true,
    onPrepareAction() {},
    onPrepareQuery() {},
    onPreviewResolution() {},
  }))

  assert.match(html, /<option value="" selected="">请选择出借机构<\/option>/)
  assert.match(html, /<option value="" selected="">请选择借方机构<\/option>/)
  assert.match(html, /<option value="" selected="">请选择币种<\/option>/)
  assert.match(html, /<option value="" selected="">请选择提议机构<\/option>/)
  assert.match(html, /预览借款方案/)
  assert.match(html, /预览展期方案/)
})
